"""
Script utilitaire pour traiter les paris stockés dans l'API Telegram Bets.
Récupère les paris non traités et les passe au système de placement de paris.
"""
import json
import sys
import os
import time
from typing import List, Dict, Optional

# Ajouter le chemin du projet au PYTHONPATH
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from Functions.TelegramBetsAPI import telegram_bets_api, send_bet_to_auxotracker, get_bet_by_id
from Functions.Bookmakers.router import place_best_bet, refresh_all_challenges, place_combined_bet
from Functions.Logs.Logger import log, log_clear_line
from Functions.Logs import BetTrace
from Functions.GetMise import get_recommended_stake
from Functions import Functions_telegram


def _report_bet_to_auxotracker(bet_id, result, mise, tipster, events_source):
    """
    Envoie le pari place a POST /api/auxobot/bets (AuxoTracker), pour qu'il
    apparaisse dans le suivi/bankroll -- gap trouve le 2026-10-16 : un pari
    place avec succes etait marque "traite" localement mais jamais remonte
    a l'API, contrairement a ce que documente /loop (skill Claude Code).
    Champs alignes sur cette doc (event_list, pas events -- different de
    l'ancien PlacerPari.py). N'echoue jamais le traitement du pari si ce
    reporting rate (deja logge dans send_bet_to_auxotracker) : le pari est
    reellement place sur le bookmaker, ca prime sur le suivi.
    """
    try:
        # Seuil suspendu remplacé par le voisin (cf. StakeScraper._selection_jouee) :
        # le suivi doit porter le pari réellement joué, pas celui du ticket.
        jouees = result.get("selections_jouees") or {}
        event_list = [{
            "equipe_1": m.get("equipe_1", ""),
            "equipe_2": m.get("equipe_2", ""),
            "selection": jouees.get(i) or m.get("selection", ""),
            "odds": result.get("odds") if i in jouees and len(events_source) == 1 else m.get("odds"),
            "sport_id": m.get("sport", "1"),
        } for i, m in enumerate(events_source)]
        bet_dict = {
            "bet_date": time.strftime('%Y-%m-%d %H:%M:%S'),
            "global_odds": result.get("odds"),
            "bet_code": f"{result.get('bookmaker', '?')}-{bet_id}",
            "result": "pending",
            "stake": mise,
            "stake_type": "currency",
            "bankroll_id": 2,
            "tipster": tipster,
            "sport_id": events_source[0].get("sport", "1") if events_source else "1",
            "event_list": event_list,
        }
        send_bet_to_auxotracker(bet_dict)
    except Exception as e:
        log(f"⚠️ Échec report AuxoTracker pour pari ID {bet_id}: {e}", "warning", clear=False)

def _parse_bet_selection(bet: Dict) -> Dict:
    """
    Parse bet['selection'] (JSON) -> dict avec clé 'matches'. Marque le pari en échec
    côté API et retourne None si absent/corrompu -- un pari non-traité dont le parsing
    échoue resterait sinon indéfiniment dans la file (process_bets_loop.py tourne en
    continu) et referait échouer le même parsing à chaque passage.
    """
    if not bet.get('selection'):
        log(f"Impossible de récupérer les données pour pari ID {bet.get('id')} (marqué échec)", "error")
        telegram_bets_api.mark_bet_as_processed(bet['id'], processed=2, error="missing_bet_data")
        return None
    try:
        sel = json.loads(bet['selection'])
        if isinstance(sel, dict) and 'matches' in sel:
            return sel
    except (json.JSONDecodeError, TypeError):
        pass
    log(f"Erreur parsing selection pour pari ID {bet.get('id')} (données corrompues, marqué échec)", "error")
    telegram_bets_api.mark_bet_as_processed(bet['id'], processed=2, error="parse_error")
    return None


def compute_recommended_stake(ref_odds, tipster: str) -> Optional[float]:
    """
    Mise recommandée via l'API AuxoTracker (recommended-stake) ; repli 1€ si l'appel échoue.

    Retourne None (au lieu d'un nombre) si l'API répond avec succès mais une mise
    <= 0 -- constaté le 2026-11-09 : un bankroll négatif côté AuxoTracker
    (bankroll=-1375€) fait ressortir des mises recommandées négatives (ex: -27,66€),
    mathématiquement "cohérentes" avec la formule (1% d'un bankroll négatif) mais
    absurdes à utiliser pour un vrai placement. Jusqu'ici ces valeurs étaient
    utilisées telles quelles -- aucun pari n'a encore atteint le placement avec une
    mise négative (tous ont échoué avant sur no_odds_found), mais rien n'empêchait
    que ça arrive. Les appelants doivent traiter None comme "ne pas placer ce pari".
    """
    try:
        stake_data = get_recommended_stake(cote=ref_odds, tipster=tipster)
        _rs = stake_data.get("recommended_stake")
        mise = float(_rs if _rs is not None else 1.0)
        if mise <= 0:
            log(f"⚠️ Mise recommandée invalide ({mise}€, tipster={tipster}) -- bankroll probablement négatif côté AuxoTracker, pari non placé", "error", clear=False)
            return None
        log(f"💰 Mise: {mise}€ (tipster={tipster}, cote={ref_odds})", "info", clear=False)
        return mise
    except Exception as e:
        log(f"⚠️ Mise par défaut 1€ ({e})", "warning", clear=False)
        return 1.0


# Sous-chaînes d'erreur traitées comme INFRASTRUCTURE/TRANSITOIRE (réseau, bridge,
# timing) -- distinctes des erreurs SÉMANTIQUES (match réellement introuvable,
# marché réellement absent) qui ne doivent jamais être auto-retentées indéfiniment
# sans revue humaine. Ajouté le 2026-11-10 : la quasi-totalité des échecs observés
# en session (timeouts de navigate/recherche/cotes, DNS, reset de connexion) étaient
# transitoires -- une connexion lente faisait échouer un pari qui aurait réussi
# quelques secondes plus tard, sans qu'aucun retraitement automatique n'existe (le
# pari restait en échec jusqu'à une relance MANUELLE via /echecs).
_TRANSIENT_ERROR_MARKERS = (
    "timeout attente réponse",
    "connection reset",
    "connection aborted",
    "read timed out",
    "nameresolutionerror",
    "failed to resolve",
    "max retries exceeded",
    "no_tab",
)

# Nombre max de retentatives AUTOMATIQUES (en plus de la 1ère tentative) pour une
# erreur transitoire avant d'abandonner et de repasser en échec classique (revue
# manuelle /echecs) -- évite une boucle infinie si le problème n'est en fait pas
# transitoire (ex: bridge durablement déconnecté).
_MAX_AUTO_RETRIES = 3


def _is_transient_error(error: Optional[str]) -> bool:
    if not error:
        return False
    low = error.lower()
    return any(marker in low for marker in _TRANSIENT_ERROR_MARKERS)


def _count_previous_attempts(trace_dir: Optional[str]) -> int:
    """Nombre de tentatives déjà enregistrées aujourd'hui pour ce pari (lignes
    label='start' dans trace.jsonl) -- sert à plafonner les retentatives
    automatiques sur erreur transitoire."""
    if not trace_dir:
        return 0
    try:
        path = os.path.join(trace_dir, "trace.jsonl")
        if not os.path.exists(path):
            return 0
        with open(path, "r", encoding="utf-8") as f:
            return sum(1 for line in f if '"label": "start"' in line)
    except Exception:
        return 0


def _execute_bet(bet_id: int, bet_data: Dict, mise: float) -> Dict:
    """
    Exécute le placement d'un pari déjà résolu (sélection parsée, mise déjà calculée/
    validée) : route vers le bookmaker (place_best_bet/place_combined_bet), reporte à
    AuxoTracker en cas de succès réel, marque le statut côté API dans tous les cas.

    Logique commune entre la boucle automatique (process_api_bets ci-dessous) et le
    placement manuel déclenché depuis Telegram (cf. place_bet_now) -- factorisée le
    2026-11-07 pour que la commande /echecs réutilise EXACTEMENT les mêmes garde-fous
    (SIMULATE_MODE, report AuxoTracker, marquage API) sans dupliquer ~80 lignes.

    Retourne le dict résultat du router, complété de 'bet_id' et 'mise'.
    """
    tipster = bet_data.get("tipster", "")
    all_matches = bet_data.get("matches", [])

    trace_dir = BetTrace.start(bet_id, {"tipster": tipster, "matches": all_matches})
    BetTrace.step(trace_dir, "mise_calculee", {"mise": mise, "ref_odds": all_matches[0].get("odds") if all_matches else bet_data.get("odds")})

    # ── Combiné : plusieurs matches → un seul ticket accumulateur ───
    if len(all_matches) > 1:
        log(f"🎯 Pari combiné ID {bet_id}: {len(all_matches)} legs", "info", clear=False)
        for m in all_matches:
            log(f"   · {m.get('equipe_1')} vs {m.get('equipe_2')} | {m.get('selection')}", "info", clear=False)
        BetTrace.step(trace_dir, "placement_tente", {"type": "combine", "bookmaker": "Lollybet", "legs": len(all_matches)})
        result = place_combined_bet(all_matches, mise, trace_dir=trace_dir)
        events_for_report = all_matches
    else:
        # ── Simple : 1 match ─────────────────────────────────────────
        if all_matches:
            match = all_matches[0]
        else:
            # Fallback champs root
            match = {
                "equipe_1": bet_data.get("equipe_1", ""),
                "equipe_2": bet_data.get("equipe_2", ""),
                "selection": bet_data.get("selection", ""),
                "odds": bet_data.get("odds"),
                "date": bet_data.get("date", ""),
                "sport": bet_data.get("sport", "1"),
                "intitule": bet_data.get("intitule", ""),
                "categorie": bet_data.get("categorie", "Temps réglementaire"),
                "combined_events": bet_data.get("combined_events", []),
            }
        match["tipster"] = tipster
        match["mise"] = mise
        match["trace_dir"] = trace_dir
        log(f"Pari simple ID {bet_id}: {match.get('equipe_1')} vs {match.get('equipe_2')} | {match.get('selection')}", "info", clear=False)
        BetTrace.step(trace_dir, "placement_tente", {"type": "simple", "match": f"{match.get('equipe_1')} vs {match.get('equipe_2')}", "selection": match.get('selection')})
        result = place_best_bet(match)
        events_for_report = [match]

    if result.get("success") and result.get("simulated"):
        # Simulation (SIMULATE_MODE côté router.py) : le bet slip a été
        # rempli mais la confirmation finale n'a PAS été cliquée -- aucun
        # argent risqué. Pour ne pas fausser l'état réel : le pari reste
        # "non traité" dans la file API (sera rejoué pour de vrai plus
        # tard) et n'est PAS reporté à AuxoTracker (pas de faux "pending").
        log(f"🧪 [SIMULATION] Pari ID {bet_id} aurait été placé sur {result.get('bookmaker')} @ {result.get('odds','?')} (mise={mise}€) — non confirmé, file d'attente inchangée", "info", clear=False)
        BetTrace.step(trace_dir, "resultat", {"success": True, "simulated": True, "bookmaker": result.get('bookmaker'), "odds": result.get('odds')})
    elif result.get("success"):
        log(f"✅ Pari placé sur {result.get('bookmaker')} @ {result.get('odds','?')} (mise={mise}€)", "info", clear=False)
        BetTrace.step(trace_dir, "resultat", {"success": True, "bookmaker": result.get('bookmaker'), "odds": result.get('odds'),
                                              "selections_jouees": result.get("selections_jouees")})
        _report_bet_to_auxotracker(bet_id, result, mise, tipster, events_for_report)
        telegram_bets_api.mark_bet_as_processed(bet_id)
    else:
        err = result.get('error', '')
        log(f"❌ Échec placement ID {bet_id}: {err}", "error", clear=False)
        BetTrace.step(trace_dir, "resultat", {"success": False, "bookmaker": result.get('bookmaker'), "error": err, "candidates": result.get('candidates')}, level="error")

        attempts = _count_previous_attempts(trace_dir)
        if _is_transient_error(err) and attempts <= _MAX_AUTO_RETRIES:
            # Erreur d'infrastructure (timeout réseau/bridge, DNS, connexion
            # réinitialisée) -- probablement résolue d'elle-même d'ici le prochain
            # passage de la boucle (~30s). Remis en file (processed=0) plutôt que
            # marqué en échec : le pari sera retenté automatiquement, sans attendre
            # une relance manuelle via /echecs. Plafonné à _MAX_AUTO_RETRIES pour ne
            # pas boucler indéfiniment si le souci n'est en fait pas transitoire.
            log(f"🔁 Erreur transitoire (tentative {attempts}/{_MAX_AUTO_RETRIES}) -- pari {bet_id} remis en file pour nouvel essai automatique", "warning", clear=False)
            telegram_bets_api.mark_bet_as_processed(bet_id, processed=0, error=f"retry_auto ({attempts}/{_MAX_AUTO_RETRIES}): {err}")
            # Marqueur pour le code appelant (process_api_bets) -- ne PAS notifier
            # Telegram pour un simple retry silencieux, seulement pour un échec
            # final (sinon l'utilisateur serait spammé à chaque timeout transitoire).
            result['auto_retrying'] = True
        else:
            telegram_bets_api.mark_bet_as_processed(
                bet_id, processed=2,
                error=err, bookmaker=result.get('bookmaker'),
                candidates=result.get('candidates'),
            )

    result['bet_id'] = bet_id
    result['mise'] = mise
    return result


def execute_direct_bet(bet_data: Dict, mise: float) -> Dict:
    """
    Placement IMMÉDIAT (canal "France Pronos Live"), sans passer par la file
    telegram_bets, mais avec le même suivi que la boucle (demande utilisateur du
    2026-12-23 : ces paris n'apparaissaient nulle part) :
      - succès réel -> remonté à AuxoTracker (bankroll) ;
      - échec -> ajouté à telegram_bets en erreur (visible dans /echecs) ;
      - trace dans Logs/bet_traces dans tous les cas.
    L'enregistrement se fait APRÈS la tentative, pour ne pas retarder un pari live.
    """
    tipster = bet_data.get("tipster", "")
    all_matches = bet_data.get("matches", [])
    direct_id = time.strftime("direct-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    trace_dir = BetTrace.start(direct_id, {"tipster": tipster, "matches": all_matches, "mode": "direct"})
    BetTrace.step(trace_dir, "mise_calculee", {"mise": mise, "ref_odds": all_matches[0].get("odds")})
    try:
        if len(all_matches) > 1:
            result = place_combined_bet(all_matches, mise, trace_dir=trace_dir)
        else:
            result = place_best_bet({**all_matches[0], "tipster": tipster, "mise": mise, "trace_dir": trace_dir})
    except Exception as e:
        # Plantage en cours de route : impossible de savoir si le pari est parti.
        result = {"success": False, "error": f"exception (vérifier sur le bookmaker avant de relancer): {e}"}

    if result.get("success"):
        BetTrace.step(trace_dir, "resultat", {"success": True, "simulated": bool(result.get("simulated")),
                                              "bookmaker": result.get("bookmaker"), "odds": result.get("odds")})
        if not result.get("simulated"):
            _report_bet_to_auxotracker(direct_id, result, mise, tipster, all_matches)
        return result

    err = result.get("error") or "inconnue"
    BetTrace.step(trace_dir, "resultat", {"success": False, "bookmaker": result.get("bookmaker"), "error": err,
                                          "candidates": result.get("candidates")}, level="error")
    # insert.php crée toujours le pari en "non traité" : le marqueur placement_direct
    # empêche process_api_bets de le rejouer s'il passe avant le marquage en échec.
    bet_id = telegram_bets_api.send_bet_to_api({**bet_data, "placement_direct": True})
    if bet_id is None:
        log("⚠️ Pari direct en échec non enregistré dans telegram_bets", "warning", clear=False)
        return result
    telegram_bets_api.mark_bet_as_processed(bet_id, processed=2, error=err,
                                            bookmaker=result.get("bookmaker"), candidates=result.get("candidates"))
    if trace_dir:
        try:  # même identifiant que dans /echecs
            os.rename(trace_dir, os.path.join(os.path.dirname(trace_dir), str(bet_id)))
        except OSError as e:
            log(f"Trace {direct_id} non renommée en {bet_id}: {e}", "warning", clear=False)
    result["bet_id"] = bet_id
    return result


def process_api_bets(limit: int = 10) -> int:
    """
    Traite les paris non traités depuis l'API.

    Args:
        limit (int): Nombre maximum de paris à traiter

    Returns:
        int: Nombre de paris traités avec succès (hors simulation)
    """
    # Récupérer les paris non traités
    unprocessed_bets = telegram_bets_api.get_unprocessed_bets(limit)

    if not unprocessed_bets:
        return 0

    log(f"Trouvé {len(unprocessed_bets)} paris non traités", "info")
    processed_count = 0

    for bet in unprocessed_bets:
        if not bet:
            continue
        bet = dict(bet)

        bet_data = _parse_bet_selection(bet)
        if not bet_data:
            continue
        if bet_data.get("placement_direct"):
            # Déjà tenté en direct (cf. execute_direct_bet) : jamais rejoué ici,
            # seulement à la main via /echecs. L'erreur d'origine n'est pas écrasée.
            telegram_bets_api.mark_bet_as_processed(bet['id'], processed=2)
            continue

        all_matches = bet_data.get("matches", [])
        ref_odds = all_matches[0].get("odds") if all_matches else bet_data.get("odds")
        mise = compute_recommended_stake(ref_odds, bet_data.get("tipster", ""))
        if mise is None:
            # Mise invalide (bankroll négatif côté AuxoTracker, cf.
            # compute_recommended_stake) -- marquer en échec explicite plutôt que
            # de tenter un placement avec une mise absurde.
            telegram_bets_api.mark_bet_as_processed(bet['id'], processed=2, error="mise_invalide: bankroll négatif ou mise <= 0 renvoyée par AuxoTracker")
            Functions_telegram.send_telegram(
                Functions_telegram.auxo_bot_id,
                f"⚠️ Pari #{bet['id']} non placé : mise recommandée invalide (bankroll probablement négatif côté AuxoTracker)."
            )
            time.sleep(2)
            continue

        result = _execute_bet(bet['id'], bet_data, mise)
        if result.get("success") and not result.get("simulated"):
            processed_count += 1
        elif not result.get("success") and not result.get("auto_retrying"):
            # Notification proactive sur échec RÉEL de placement automatique --
            # PAS pour un simple retry silencieux sur erreur transitoire (cf.
            # auto_retrying dans _execute_bet) -- sinon l'utilisateur serait
            # spammé à chaque timeout réseau/bridge résolu tout seul au passage
            # suivant.
            # demande utilisateur du 2026-11-08 : un pari non traité (statut 0) doit
            # être laissé à ce process_bets_loop.py (pas repris manuellement via
            # /echecs), mais sans message d'erreur l'utilisateur ne découvrait l'échec
            # qu'en consultant /echecs plus tard. Pas de doublon avec le flux manuel
            # (place_bet_now déclenché depuis /echecs), qui donne déjà un retour
            # direct via le bouton cliqué -- cette notification ne concerne QUE le
            # chemin automatique (cette boucle).
            match = all_matches[0] if all_matches else bet_data
            desc = f"{match.get('equipe_1', '?')} vs {match.get('equipe_2', '?')}"
            Functions_telegram.send_telegram(
                Functions_telegram.auxo_bot_id,
                f"❌ Échec placement automatique pari #{bet['id']}: {desc}\n"
                f"Raison: {result.get('error', 'inconnue')}"
            )

        time.sleep(2)

    return processed_count


def preview_bet(bet_id: int):
    """
    Prépare un aperçu (match(s) + mise suggérée) pour validation manuelle via Telegram
    (commande /echecs, cf. SCRIPTS_WATCH/main-1.py) -- AUCUN placement effectué ici.

    Marque le pari `processed=2, error="manual_review_en_cours"` dès l'aperçu généré,
    pour le sortir de la file "non traité" (processed=0) le temps que l'utilisateur
    réponde OUI/NON dans Telegram -- sans ça, la boucle automatique process_bets_loop.py
    (qui tourne en continu, poll toutes les 30s) pourrait saisir le MÊME pari pendant
    l'attente de la réponse humaine et le placer deux fois (double mise réelle).

    Retourne un dict {'id', 'bet_data', 'matches', 'mise'} ou None si introuvable/corrompu.
    """
    bet = get_bet_by_id(bet_id)
    if not bet:
        return None
    bet_data = _parse_bet_selection(bet)
    if not bet_data:
        return None
    telegram_bets_api.mark_bet_as_processed(bet_id, processed=2, error="manual_review_en_cours")
    all_matches = bet_data.get("matches", [])
    ref_odds = all_matches[0].get("odds") if all_matches else bet_data.get("odds")
    mise = compute_recommended_stake(ref_odds, bet_data.get("tipster", ""))
    # None (mise invalide, cf. compute_recommended_stake) -> 0.0 pour l'aperçu
    # Telegram : le champ 'mise' doit rester un nombre affichable (main-1.py le
    # formate en {:.2f}), 0.0 sert de signal visible pour ne pas cliquer "Auto"
    # aveuglément plutôt que de faire planter l'aperçu.
    return {"id": bet_id, "bet_data": bet_data, "matches": all_matches, "mise": mise if mise is not None else 0.0}


def place_bet_now(bet_id: int, mise: float) -> Dict:
    """
    Placement manuel déclenché depuis Telegram après confirmation utilisateur (réponse
    OUI à l'aperçu de preview_bet) -- réutilise _execute_bet, donc exactement les mêmes
    garde-fous que la boucle automatique (SIMULATE_MODE, report AuxoTracker, marquage API).
    """
    bet = get_bet_by_id(bet_id)
    if not bet:
        return {"success": False, "error": "bet_not_found"}
    bet_data = _parse_bet_selection(bet)
    if not bet_data:
        return {"success": False, "error": "parse_error_or_missing"}
    return _execute_bet(bet_id, bet_data, mise)


def place_bet_manually(bet_id: int, mise: float, odds_override: float = None) -> Dict:
    """
    Enregistre un pari comme placé MANUELLEMENT par l'utilisateur lui-même chez le
    bookmaker de son choix -- déclenché depuis le bouton "📝 Manuel" de /echecs (cf.
    SCRIPTS_WATCH/main-1.py), alternative à place_bet_now ("🤖 Auto") quand l'utilisateur
    préfère parier lui-même plutôt que de laisser le bot chercher/placer automatiquement.

    NE TENTE AUCUN placement automatisé (pas d'appel au router/bridge) : se contente de
    reporter le pari à AuxoTracker (suivi/bankroll), puis marque le pari traité côté API
    telegram_bets. `mise` et `odds_override` DOIVENT être les valeurs RÉELLES utilisées
    par l'utilisateur chez le bookmaker (demandées explicitement avant validation, cf.
    main-1.py) -- la cote du ticket d'origine n'est qu'un repli si `odds_override` est
    omis, le marché ayant pu bouger entre l'extraction du ticket et le pari réel.
    """
    bet = get_bet_by_id(bet_id)
    if not bet:
        return {"success": False, "error": "bet_not_found"}
    bet_data = _parse_bet_selection(bet)
    if not bet_data:
        return {"success": False, "error": "parse_error_or_missing"}

    tipster = bet_data.get("tipster", "")
    all_matches = bet_data.get("matches", [])
    ref_odds = odds_override if odds_override is not None else (all_matches[0].get("odds") if all_matches else bet_data.get("odds"))

    trace_dir = BetTrace.start(bet_id, {"tipster": tipster, "matches": all_matches, "mode": "manuel"})
    BetTrace.step(trace_dir, "placement_manuel", {"mise": mise, "odds": ref_odds, "odds_override": odds_override})

    event_list = [{
        "equipe_1": m.get("equipe_1", ""),
        "equipe_2": m.get("equipe_2", ""),
        "selection": m.get("selection", ""),
        "odds": m.get("odds"),
        "sport_id": m.get("sport", "1"),
    } for m in all_matches]
    auxo_bet_dict = {
        "bet_date": time.strftime('%Y-%m-%d %H:%M:%S'),
        "global_odds": ref_odds,
        "bet_code": f"Manuel-{bet_id}",
        "result": "pending",
        "stake": mise,
        "stake_type": "currency",
        "bankroll_id": 2,
        "tipster": tipster,
        "sport_id": all_matches[0].get("sport", "1") if all_matches else "1",
        "event_list": event_list,
    }
    auxo_id = send_bet_to_auxotracker(auxo_bet_dict)
    if auxo_id is None:
        log(f"❌ Échec report AuxoTracker (manuel) pour pari ID {bet_id}", "error", clear=False)
        BetTrace.step(trace_dir, "resultat", {"success": False, "error": "auxotracker_report_failed"}, level="error")
        return {"success": False, "error": "auxotracker_report_failed", "bet_id": bet_id, "mise": mise}

    log(f"📝 Pari ID {bet_id} enregistré en manuel (mise={mise}€, cote={ref_odds})", "info", clear=False)
    BetTrace.step(trace_dir, "resultat", {"success": True, "manuel": True, "odds": ref_odds, "auxotracker_id": auxo_id})
    telegram_bets_api.mark_bet_as_processed(bet_id)
    return {"success": True, "bookmaker": "Manuel", "odds": ref_odds, "manual": True, "bet_id": bet_id, "mise": mise}


def get_betting_statistics() -> Dict:
    """
    Récupère les statistiques des paris depuis l'API.
    
    Returns:
        Dict: Statistiques des paris
    """
    try:
        # Récupérer tous les paris (limite élevée pour avoir une vue d'ensemble)
        all_bets = telegram_bets_api.get_unprocessed_bets(1000)
        processed_bets = []
        
        # TODO: Ajouter une méthode pour récupérer les paris traités
        # En attendant, on peut faire une estimation
        
        stats = {
            "total_unprocessed": len(all_bets),
            "tipsters": {},
            "categories": {},
            "recent_bets": all_bets[:5]  # Les 5 derniers paris
        }
        
        # Analyser les paris par tipster et catégorie
        for bet in all_bets:
            tipster = bet.get("tipster", "unknown")
            categorie = bet.get("categorie", "unknown")
            
            stats["tipsters"][tipster] = stats["tipsters"].get(tipster, 0) + 1
            stats["categories"][categorie] = stats["categories"].get(categorie, 0) + 1
        
        return stats
        
    except Exception as e:
        print(f"Erreur lors de la récupération des statistiques: {e}")
        return {"error": str(e)}


def monitor_telegram_bets():
    """
    Fonction de monitoring pour afficher les statistiques des paris.
    """
    try:
        stats = get_betting_statistics()
        
        print("\n=== STATISTIQUES PARIS TELEGRAM ===")
        print(f"Paris non traités: {stats.get('total_unprocessed', 0)}")
        
        print("\nRépartition par tipster:")
        for tipster, count in stats.get('tipsters', {}).items():
            print(f"  - {tipster}: {count} paris")
        
        print("\nRépartition par catégorie:")
        for categorie, count in stats.get('categories', {}).items():
            print(f"  - {categorie}: {count} paris")
        
        print("\nDerniers paris reçus:")
        for bet in stats.get('recent_bets', []):
            print(f"  - ID {bet.get('id')}: {bet.get('equipe_1')} vs {bet.get('equipe_2')} ({bet.get('tipster')})")
        
        print("=" * 40)
        
    except Exception as e:
        print(f"Erreur lors du monitoring: {e}")


if __name__ == "__main__":
    # Exemple d'utilisation
    print("Script de traitement des paris API Telegram")
    
    # Afficher les statistiques
    monitor_telegram_bets()
    
    # Pour tester le traitement, décommentez les lignes suivantes:
    # from ChromeDriver.SetDriver import driver
    # processed = process_api_bets(driver, limit=5)
    # print(f"Nombre de paris traités: {processed}")