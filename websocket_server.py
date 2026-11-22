"""
Serveur WebSocket Python ↔ Extension Chrome 1xBet.

Lance un serveur asyncio sur ws://localhost:<port> (9999 par défaut).
Les fonctions Selenium existantes (GetScoreActuel, GetAndPlaceBet, etc.)
appellent les méthodes de ExtensionBridge au lieu de driver.find_element.

Plusieurs scripts peuvent tourner en même temps : chaque script a SON PROPRE
port (cf. WS_PORT en tête de chaque SCRIPTS_*/*.py, et la liste WS_PORTS dans
chrome_extension/service_worker.js) et donc SON PROPRE onglet Chrome, ouvert
une seule fois au premier navigate() puis réutilisé pour tous les appels
suivants (self._tab_id, injecté automatiquement par _send_and_wait) — jamais
"l'onglet 1xBet actif", qui aurait pu appartenir à un autre script.

Usage :
    bridge = ExtensionBridge(port=9001)
    bridge.start()          # lance le thread WS en arrière-plan
    # ... puis dans le code martingale :
    state  = bridge.get_state()
    result = bridge.place_bet(market='15A', mise=2.5)
    bridge.delete_bet()
"""

import asyncio
import json
import queue
import threading
import time
import websockets
import websockets.server

WS_PORT = 9999
WS_HOST = 'localhost'

# ─── Bridge singleton ─────────────────────────────────────────────────────────

class ExtensionBridge:
    def __init__(self, port=WS_PORT):
        self._port = port
        self._loop = None
        self._thread = None
        self._ws_client = None          # connexion WebSocket active avec l'extension
        self._response_queues = {}      # action_id → queue.Queue(1)
        self._score_callback = None     # appelé à chaque push de score
        self._game_callback = None
        self._connected = False
        self._lock = threading.Lock()
        self._req_counter = 0
        self._tab_id = None             # onglet dédié à CE process, fixé au 1er navigate()

    # ─── Démarrage serveur ────────────────────────────────────────────────────

    def start(self):
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        print(f'[WS] Serveur WebSocket démarré sur ws://{WS_HOST}:{self._port}')

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._serve())

    async def _serve(self):
        async with websockets.serve(self._handler, WS_HOST, self._port):
            await asyncio.Future()  # tourne indéfiniment

    async def _handler(self, websocket):
        self._ws_client = websocket
        self._connected = True
        print('[WS] Extension Chrome connectée')
        try:
            async for raw in websocket:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                await self._handle_message(msg)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self._ws_client = None
            self._connected = False
            print('[WS] Extension Chrome déconnectée')

    async def _handle_message(self, msg):
        action = msg.get('action')

        # Push score depuis MutationObserver → callback Python
        if action == 'score_update':
            if self._score_callback:
                self._score_callback(msg.get('score'), msg)
            return

        if action == 'game_update':
            if self._game_callback:
                self._game_callback(msg.get('jeu'), msg.get('set_actuel'), msg)
            return

        # Réponse à une commande envoyée par Python (identifiée par req_id)
        req_id = msg.get('req_id')
        if req_id and req_id in self._response_queues:
            self._response_queues[req_id].put_nowait(msg)
            return

        # extension_ready : log seulement
        if action == 'extension_ready':
            print(f"[WS] Extension prête — version {msg.get('version')}")

    # ─── Envoi synchrone avec attente de réponse ─────────────────────────────

    def _send_and_wait(self, msg, timeout=10):
        """Envoie msg à l'extension et attend la réponse. Thread-safe."""
        if not self._connected or not self._ws_client:
            raise RuntimeError('Extension Chrome non connectée')

        with self._lock:
            self._req_counter += 1
            req_id = f'req_{self._req_counter}'

        msg['req_id'] = req_id
        # Cible toujours l'onglet dédié à ce process une fois connu (sauf si l'appelant
        # a explicitement fourni le sien, ex: navigate() au tout premier appel) — c'est
        # ce qui permet à plusieurs scripts de tourner en même temps sans se marcher
        # sur les pieds (cf. docstring du module).
        if self._tab_id is not None:
            msg.setdefault('tab_id', self._tab_id)
        resp_queue = queue.Queue(1)
        self._response_queues[req_id] = resp_queue

        # Envoyer depuis le loop asyncio
        asyncio.run_coroutine_threadsafe(
            self._ws_client.send(json.dumps(msg)),
            self._loop
        )

        try:
            resp = resp_queue.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f'Timeout attente réponse action={msg.get("action")}')
        finally:
            self._response_queues.pop(req_id, None)

        return resp

    # ─── API publique (appelée par le code martingale) ────────────────────────

    def wait_connected(self, timeout=30):
        """Bloque jusqu'à ce que l'extension se connecte."""
        start = time.time()
        while not self._connected:
            if time.time() - start > timeout:
                raise TimeoutError('Extension Chrome non connectée après %ds' % timeout)
            time.sleep(0.5)

    def get_state(self):
        """Retourne {score, set_actuel, jeu_actuel, players, url, isMatchPage}."""
        resp = self._send_and_wait({'action': 'get_state'})
        return resp.get('data') or {}

    def get_players(self):
        """Retourne {p1, p2}."""
        resp = self._send_and_wait({'action': 'get_players'})
        return resp.get('p1'), resp.get('p2')

    def navigate(self, url, force=False):
        """
        Navigue vers url. Au tout premier appel (self._tab_id encore None), l'extension
        ouvre un NOUVEL onglet rien que pour ce process — jamais un onglet existant qui
        pourrait appartenir à un autre script. Les appels suivants réutilisent ce même
        onglet (tab_id mémorisé, ré-injecté automatiquement par _send_and_wait).

        force=True (ajouté le 2026-11-06) : contourne l'optimisation "même URL =
        pas de rechargement" côté extension. À utiliser pour une page dont le
        contenu peut changer sans que l'URL change (SPA) -- ex: la recherche de
        match live navigue vers la même config.site_url à chaque tentative ; sans
        force, aucun vrai rechargement n'avait jamais lieu après le tout premier
        appel, et si 1xBet affichait un autre contenu (foot, basket) sur cette
        même URL, la page restait figée dessus indéfiniment.

        timeout=50 (relevé 20 -> 30 le 2026-11-09, puis -> 50 le 2026-11-10) :
        côté extension, waitForTabLoad() (service_worker.js) a son propre timer
        de repli, relevé à 45000ms le 2026-11-10 (retour utilisateur direct : la
        page était encore visiblement en train de charger à l'abandon, malgré un
        premier relevé à 25000ms) -- avec un timeout client trop proche de ce
        délai, la réponse serveur (qui arrive TOUJOURS, au plus tard à 45s +
        marge de transit réseau) peut atterrir juste après que Python ait déjà
        abandonné (même course déjà rencontrée et corrigée le 2026-10-30 sur un
        autre repli côté extension -- cf. historique). Un timeout client
        strictement plus grand que le pire cas serveur élimine cette course.
        """
        resp = self._send_and_wait({'action': 'navigate', 'url': url, 'force': force}, timeout=50)
        if resp.get('tab_id'):
            self._tab_id = resp['tab_id']
        return resp

    def place_bet(self, market, mise, tab_index=None):
        """Clique sur le marché et remplit la mise. Retourne {success, cote, error}."""
        return self._send_and_wait({
            'action': 'place_bet',
            'market': market,
            'mise': mise,
            'tab_index': tab_index,
        })

    def set_stake(self, mise):
        """Remplit la mise sur un marché déjà sélectionné (via select_market/select_combined_markets)."""
        return self._send_and_wait({'action': 'set_stake', 'mise': mise})

    def validate_bet(self, confirm=True, expected_mise=None):
        """
        Confirme (ou annule) le pari. Retourne {validated, accepted}.

        expected_mise (optionnel) : si fourni, l'extension revérifie que le champ de
        mise contient bien cette valeur juste avant de cliquer "Placer le pari" (même
        garde-fou que la branche Selenium de ValidationDuParis.py) -- sans ça, un
        champ resté sur une ancienne valeur pouvait valider un pari avec le mauvais
        montant (signalé le 2026-11-03). Retourne {validated:False, error:'mise_mismatch',
        expected, actual} si ça ne correspond pas, sans jamais cliquer.
        """
        payload = {'action': 'validate_bet', 'confirm': confirm}
        if expected_mise is not None:
            payload['expected_mise'] = expected_mise
        return self._send_and_wait(payload)

    def delete_bet(self):
        """Supprime tous les paris du betslip."""
        return self._send_and_wait({'action': 'delete_bet'})

    def get_result(self):
        """Lit WIN/LOSE dans le betslip. Retourne {result: 'WIN'|'LOSE'|None}."""
        return self._send_and_wait({'action': 'get_result'})

    def search_match(self, equipe1, equipe2):
        """Recherche un match par noms d'équipes. Retourne {found, url, team1, team2} ou {found:False, candidates:[...]}."""
        return self._send_and_wait({'action': 'search_match', 'equipe1': equipe1, 'equipe2': equipe2}, timeout=60)

    def click_search_button(self):
        """
        Étape 1/2 de la recherche : clique le bouton recherche (navigue vers /search-events).
        timeout=25 > les 20000ms de waitFor() côté content script (1xbet.js) -- sinon
        Python abandonne (TimeoutError générique, aucune réponse logguée) juste avant
        que l'extension renvoie sa vraie réponse ({success:False, error:'search_button_not_found'}),
        masquant la cause réelle (constaté le 2026-10-16).
        """
        return self._send_and_wait({'action': 'click_search_button'}, timeout=25)

    def capture_screenshot(self, save_path=None):
        """
        Capture un PNG de l'onglet de ce bridge (générique, marche pour n'importe
        quel pont — 1xBet comme Stake). Utilisé par Functions/Logs/BetTrace.py pour
        le trace forensique d'un pari en échec. Retourne le chemin sauvegardé, ou
        None si la capture a échoué (ne lève jamais — un échec de screenshot ne doit
        pas faire planter le vrai traitement du pari).
        """
        try:
            resp = self._send_and_wait({'action': 'capture_screenshot'}, timeout=10)
            data_url = resp.get('image')
            if not data_url or not save_path:
                return None
            import base64
            header, _, b64data = data_url.partition(',')
            with open(save_path, 'wb') as f:
                f.write(base64.b64decode(b64data))
            return save_path
        except Exception as e:
            print(f"[WS] capture_screenshot échouée: {e}")
            return None

    def search_on_results_page(self, equipe1, equipe2):
        """Étape 2/2 : tape le texte et lit les résultats, une fois sur /search-events."""
        return self._send_and_wait({'action': 'search_on_results_page', 'equipe1': equipe1, 'equipe2': equipe2}, timeout=25)

    def select_market(self, categorie, type_de_pari, selection):
        """Sélectionne un marché/pari simple. Retourne {success, cote} ou {success:False, candidates:[...]}."""
        return self._send_and_wait({
            'action': 'select_market',
            'categorie': categorie,
            'type_de_pari': type_de_pari,
            'selection': selection,
        }, timeout=15)

    def select_combined_markets(self, legs):
        """Sélectionne plusieurs marchés (pari combiné / constructor bet). legs: [{categorie, type_de_pari, selection}, ...]."""
        return self._send_and_wait({'action': 'select_combined_markets', 'legs': legs}, timeout=30)

    def load_coupon_code(self, code):
        """Charge un code coupon 1xBet dans le panneau dédié."""
        return self._send_and_wait({'action': 'load_coupon_code', 'code': code}, timeout=15)

    def debug_list_tabs(self):
        """DEBUG uniquement : liste tous les onglets 1xBet détectés par l'extension."""
        return self._send_and_wait({'action': 'debug_list_tabs'}, timeout=10)

    def debug_list_category_options(self):
        """DEBUG uniquement : ouvre le dropdown de catégorie, liste les options sans cliquer, referme."""
        return self._send_and_wait({'action': 'debug_list_category_options'}, timeout=10)

    def click_category_option(self, text):
        """Port de RetourTpsRegMobile : clique une option déjà visible du dropdown de catégorie."""
        return self._send_and_wait({'action': 'click_category_option', 'text': text}, timeout=10)

    def scan_league_list(self):
        """Port de classementeDeMatch (page desktop 'à venir') : liste des ligues [{name, href}]."""
        return self._send_and_wait({'action': 'scan_league_list'}, timeout=45)

    def scan_full_league_menu(self):
        """Port de newclassementeDeMatch (classement complet) : menu latéral complet des compétitions [{name, href}]."""
        # Dépliage/repliage de chaque groupe (~2s chacun, comme le Selenium d'origine).
        return self._send_and_wait({'action': 'scan_full_league_menu'}, timeout=300)

    def scan_league_matches(self):
        """Port de classementeDeMatch : matchs de la page de ligue desktop courante."""
        return self._send_and_wait({'action': 'scan_league_matches'}, timeout=30)

    def open_category_and_search(self, categorie_text, key):
        """Port d'AfficherParisMobile : ouvre le dropdown de catégorie puis filtre par recherche."""
        return self._send_and_wait({
            'action': 'open_category_and_search',
            'categorie_text': categorie_text,
            'key': key,
        }, timeout=25)

    def select_category_option(self, categorie_text):
        """Sélectionne l'option du dropdown de catégorie (une seule fois, sans recherche)."""
        return self._send_and_wait({
            'action': 'select_category_option',
            'categorie_text': categorie_text,
        }, timeout=10)

    def search_market_key(self, key, categorie_text=None):
        """Retape la recherche (key) sans rouvrir le dropdown — pour le fallback de clés.
        categorie_text permet de re-sélectionner la bonne catégorie si le site a besoin
        d'un rechargement (liste de marchés vide) qui bascule d'onglet."""
        return self._send_and_wait({
            'action': 'search_market_key',
            'key': key,
            'categorie_text': categorie_text,
        }, timeout=15)

    def read_ball_indicator(self):
        """Port de la lecture 'balle' de GetBetOld.py. Retourne {success, hasBall}."""
        return self._send_and_wait({'action': 'read_ball_indicator'}, timeout=10)

    def select_market_by_text(self, text):
        """Port de GetBetOld.py : sélectionne le marché dont le nom contient `text`."""
        return self._send_and_wait({'action': 'select_market_by_text', 'text': text}, timeout=25)

    def debug_scan_classes(self, keywords):
        """DEBUG uniquement : scanne les classNames de l'onglet 1xBet contenant un des mots-clés donnés."""
        return self._send_and_wait({'action': 'debug_scan_classes', 'keywords': keywords}, timeout=15)

    def debug_count_selector(self, selector):
        """DEBUG uniquement : compte les éléments correspondant à un sélecteur CSS exact."""
        return self._send_and_wait({'action': 'debug_count_selector', 'selector': selector}, timeout=15)

    def debug_get_text(self, selector=None, click_selector=None, max_len=20000, html=False,
                        scroll_rounds=0, scroll_wait_ms=800):
        """DEBUG uniquement : texte visible d'un sélecteur (page entière si omis).
        click_selector clique chaque élément matché avant lecture (ex: déplier un
        accordéon). html=True retourne outerHTML (structure DOM) au lieu du texte
        visible -- utile quand le texte seul perd la structure (lignes de tableau,
        attributs data-*, etc.). scroll_rounds>0 scrolle la page en bas N fois
        (scroll_wait_ms entre chaque) avant de lire -- pour déclencher le lazy-load
        d'une liste à scroll infini (ex: historique de paris 1xBet), s'arrête tôt si
        la hauteur de page ne grandit plus pendant 2 tours."""
        return self._send_and_wait({
            'action': 'debug_get_text',
            'selector': selector,
            'clickSelector': click_selector,
            'maxLen': max_len,
            'html': html,
            'scrollRounds': scroll_rounds,
            'scrollWaitMs': scroll_wait_ms,
        }, timeout=15 + scroll_rounds * (scroll_wait_ms / 1000 + 0.5))

    def get_match_list(self):
        """Retourne [{leagueName, matches:[{p1,p2,score,url,hasBall}]}]."""
        resp = self._send_and_wait({'action': 'get_match_list'}, timeout=40)
        return resp.get('leagues', []) or []

    def on_score(self, callback):
        """callback(score_str, raw_msg) appelé à chaque changement de score."""
        self._score_callback = callback

    def on_game(self, callback):
        """callback(jeu_dict, set_actuel, raw_msg) appelé à chaque changement de jeu."""
        self._game_callback = callback

    @property
    def connected(self):
        return self._connected


# ─── Instance globale ─────────────────────────────────────────────────────────

bridge = ExtensionBridge()

_bridge_started = False


def start_bridge(wait_timeout: int = 0, port: int = WS_PORT):
    """
    Démarre le serveur WebSocket et branche les callbacks score.
    À appeler au début du script principal (avant all_script).

    Args:
        wait_timeout: si > 0, bloque jusqu'à ce que l'extension se connecte (secondes).
                      0 = démarrage sans attente (l'extension peut se connecter plus tard).
        port: port WS dédié à CE script (cf. WS_PORT en tête de chaque SCRIPTS_*/*.py
              et la liste WS_PORTS dans chrome_extension/service_worker.js). Chaque
              script doit avoir le sien pour pouvoir tourner en parallèle des autres
              sans se marcher dessus — ne pas réutiliser le même port pour deux
              scripts lancés en même temps.
    """
    global _bridge_started
    if _bridge_started:
        return
    bridge._port = port
    bridge.start()
    _bridge_started = True
    # Brancher les callbacks score du BridgeAdapter
    try:
        from Functions.BridgeAdapter import setup_score_callbacks
        setup_score_callbacks()
    except Exception:
        pass
    if wait_timeout > 0:
        print(f'[WS] Attente connexion extension Chrome ({wait_timeout}s max)...')
        bridge.wait_connected(timeout=wait_timeout)
        print('[WS] Extension connectée ✓')
    else:
        print('[WS] Serveur WebSocket démarré — en attente de l\'extension Chrome...')


if __name__ == '__main__':
    start_bridge(wait_timeout=30)
    print('Extension connectée, état:', bridge.get_state())
