# -*- coding: utf-8 -*-
"""
StakeBridge — pont WebSocket dédié à Stake.bet (port distinct du bridge 1xBet :
Functions/Bookmakers/StakeBridge.STAKE_WS_PORT = 10101, cf. service_worker.js
WS_PORTS), utilisé par StakeScraper quand l'extension Chrome est connectée.

Même mécanisme que websocket_server.ExtensionBridge pour 1xBet (port dédié,
onglet dédié ouvert au premier navigate() puis réutilisé) — instance séparée
car Stake a son propre onglet/port, pour pouvoir tourner en parallèle du
bridge 1xBet dans le même process (router.py compare les cotes des deux
bookmakers).
"""
import os

from websocket_server import ExtensionBridge

# Override possible via STAKE_BRIDGE_PORT (lu une seule fois, à l'import) --
# permet à un process qui tourne en parallèle d'un autre (ex: SCRIPTS_WATCH/main-1.py
# à côté de process_bets_loop.py) d'utiliser un port dédié pour éviter une collision
# de bind -- cf. main-1.py qui fixe cette variable avant ses propres imports.
STAKE_WS_PORT = int(os.getenv('STAKE_BRIDGE_PORT', '10101'))


class StakeExtensionBridge(ExtensionBridge):
    def get_state(self):
        """Retourne {loggedIn, url}."""
        resp = self._send_and_wait({'action': 'stake_get_state'}, timeout=10)
        return resp.get('data') or {}

    def search_match(self, equipe1: str, timeout: int = 90) -> dict:
        """Tape equipe1 dans la recherche Stake. Retourne {found, candidates: [{text, url}]}.

        timeout=90 (relevé 20 -> 28 -> 65 -> 90 le 2026-11-10 -- toujours
        insuffisant à chaque étape d'après retour utilisateur, "le loader du
        site tournait encore" à l'abandon) -- searchMatch (stake.js) attend
        maintenant explicitement la disparition du splash-screen Stake
        (_waitForPreloaderGone, jusqu'à 20s) avant de commencer, PUIS peut
        enchaîner jusqu'à 3 appels _typeAndCollect en repli (nom complet,
        mot-clé seul, variante de casse), chacun pollant jusqu'à 18s -- pire cas
        ~75s côté JS, qu'un timeout Python trop juste coupait avant la réponse
        (constaté à répétition : "Timeout attente réponse
        action=stake_search_match")."""
        return self._send_and_wait({'action': 'stake_search_match', 'equipe1': equipe1}, timeout=timeout)

    def get_odds(self, search_labels: list, timeout: int = 10) -> dict:
        """Retourne {found, odds} pour la première variante de label trouvée."""
        return self._send_and_wait({'action': 'stake_get_odds', 'search_labels': search_labels}, timeout=timeout)

    def get_dnb_odds(self, team_idx: int, timeout: int = 10) -> dict:
        """Cote Draw No Bet (Handicap X (0)) pour l'équipe 1 ou 2."""
        return self._send_and_wait({'action': 'stake_get_odds', 'dnb_team_idx': team_idx}, timeout=timeout)

    def get_table_market_odds(self, handicap_market: dict, timeout: int = 65) -> dict:
        """Cote d'un marché "table à 2 colonnes" (tennis) -- Handicap de sets/jeux,
        Total de jeux (global ou par joueur) -- le nom de colonne n'est pas dans le
        bouton (cf. stake.js _findTableMarketButton). handicap_market: dict avec
        marketLabel (nom exact) OU marketSubstrings (liste), + targetName + handicapValue.

        timeout=65 (relevé 10 -> 16 -> 22 -> 65 le 2026-11-10) -- le chemin props
        joueur (_findPlayerStatContainer, cf. stake.js) attend maintenant la
        disparition du splash-screen Stake (jusqu'à 20s), PUIS fait du polling
        jusqu'à 18s pour trouver le joueur PUIS jusqu'à 18s pour déplier son
        accordéon -- pire cas ~56s côté JS avant même la marge réseau du bridge --
        un timeout Python trop juste coupait la réponse avant qu'elle n'arrive
        (constaté à répétition : "Timeout attente réponse action=stake_get_odds"
        sur un prop alors que le marché était bel et bien trouvé peu après côté JS)."""
        return self._send_and_wait({
            'action': 'stake_get_odds',
            'handicap_market': handicap_market,
        }, timeout=timeout)

    def place_bet(self, search_labels: list = None, mise: float = None, dnb_team_idx: int = None,
                  handicap_market: dict = None, dry_run: bool = False, timeout: int = 70) -> dict:
        """Clique la sélection (par label, DNB, ou handicap de sets/jeux), saisit la
        mise, confirme. Retourne {success, error?}.
        dry_run=True : s'arrête juste avant le clic de confirmation finale (aucun pari réel) —
        retourne {success: True, simulated: True} si tout le reste s'est bien déroulé.

        timeout=70 (relevé 20 -> 26 -> 70 le 2026-11-10) -- pour un marché props
        joueur (handicap_market avec playerSubstrings), l'attente du splash-screen
        + la recherche du joueur + l'ouverture de son accordéon peuvent prendre
        jusqu'à ~56s de polling côté JS (cf. get_table_market_odds) AVANT même le
        clic + la saisie de la mise + la confirmation qui suivent."""
        return self._send_and_wait({
            'action': 'stake_place_bet',
            'search_labels': search_labels,
            'mise': mise,
            'dnb_team_idx': dnb_team_idx,
            'handicap_market': handicap_market,
            'dry_run': dry_run,
        }, timeout=timeout)

    def place_same_game_multi(self, combined_legs: list, mise: float, dry_run: bool = False, timeout: int = 40) -> dict:
        """
        combined_legs: [{'search_labels': [...]} | {'handicap_market': {...}}, ...] --
        handicap_market pour les marchés "table à 2 colonnes" (Total, Handicap de
        sets/jeux -- cf. StakeScraper._match_table_market), search_labels sinon.
        Place un pari combiné sur le même match (onglet "Pari Multiple sur un Même Match").
        dry_run=True : s'arrête juste avant le clic "Parier" final (aucun pari réel).
        """
        return self._send_and_wait({
            'action': 'stake_place_sgm',
            'combined_legs': combined_legs,
            'mise': mise,
            'dry_run': dry_run,
        }, timeout=timeout)

    def reset_betslip(self, timeout: int = 10) -> dict:
        """Vide le betslip. À appeler UNE fois avant la 1ère jambe d'un combiné
        multi-matchs (les jambes suivantes ne doivent PAS reset, cf. add_combo_leg)."""
        return self._send_and_wait({'action': 'stake_reset_betslip'}, timeout=timeout)

    def add_combo_leg(self, search_labels: list = None, dnb_team_idx: int = None,
                      handicap_market: dict = None, timeout: int = 15) -> dict:
        """Ajoute UNE jambe d'un combiné multi-matchs (accumulateur, matchs
        différents) sans vider le betslip -- appeler stake_bridge.navigate() vers le
        match de cette jambe juste avant. Stake accumule automatiquement une section
        "Pari multiple" dans le betslip dès 2 jambes de matchs différents ajoutées.
        Retourne {clicked: bool}."""
        return self._send_and_wait({
            'action': 'stake_add_combo_leg',
            'search_labels': search_labels,
            'dnb_team_idx': dnb_team_idx,
            'handicap_market': handicap_market,
        }, timeout=timeout)

    def confirm_combo(self, mise: float, dry_run: bool = False, timeout: int = 15) -> dict:
        """Saisit la mise du combiné (section "Pari multiple" du betslip, pas les
        paris simples individuels) et confirme. dry_run=True : s'arrête avant le clic
        de confirmation finale (aucun pari réel)."""
        return self._send_and_wait({
            'action': 'stake_confirm_combo',
            'mise': mise,
            'dry_run': dry_run,
        }, timeout=timeout)


stake_bridge = StakeExtensionBridge(port=STAKE_WS_PORT)
_stake_bridge_started = False


def start_stake_bridge(wait_timeout: int = 0, port: int = STAKE_WS_PORT):
    """Démarre le serveur WebSocket dédié Stake. Idempotent (sans effet si déjà démarré).

    port: port WS dédié à CE process (même principe que websocket_server.start_bridge
    pour le bridge 1xBet, cf. router.py qui utilise le port 10102 au lieu du 9999 par
    défaut de main-1.py) -- deux process qui tournent en même temps (ex: main-1.py et
    process_bets_loop.py) ne doivent PAS partager le même port, sinon le second ne
    peut pas bind et retombe en silence sur Selenium (constaté le 2026-11-01).
    """
    global _stake_bridge_started
    if _stake_bridge_started:
        return
    stake_bridge._port = port
    stake_bridge.start()
    _stake_bridge_started = True
    if wait_timeout > 0:
        print(f'[WS:{port}] Attente connexion extension Chrome (Stake, {wait_timeout}s max)...')
        stake_bridge.wait_connected(timeout=wait_timeout)
        print(f'[WS:{port}] Extension connectée (Stake) ✓')
    else:
        print(f'[WS:{port}] Serveur WebSocket démarré (Stake) — en attente de l\'extension Chrome...')


def is_connected() -> bool:
    return stake_bridge.connected
