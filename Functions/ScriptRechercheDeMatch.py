import inspect
import json
import os
import sys
import time
from datetime import datetime


# ---------------------------------------------------------------------------
# Plus aucun scriptType ne passe par ce proxy local — 030 a rejoint BREAK/HOLD
# le 2026-10-15 sur la vraie proba API (prob_030, cf. _ALL_SCRIPT_TYPES dans
# Functions_stats.py). Tous les scriptTypes (15A/30A/40A/150/015/300/030/400/
# 4015/4030/4P/5P/6P/BREAK/HOLD) sont désormais décidés par
# Functions_stats.compute_script_types_from_match_data, à partir des probas/
# edges/tightness déjà calculés par l'API pour ce match précis (aucun
# recalcul local), voir traiter_matchlist(). _THRESHOLDS/_BASE_SCRIPTS/
# _RISKY_SCRIPTS restent vides (pas supprimés) : compute_script_types() ci-
# dessous reste un no-op volontaire, au cas où un futur scriptType sans
# équivalent API en aurait besoin.
# ---------------------------------------------------------------------------
_THRESHOLDS = {}

_BASE_SCRIPTS  = []
_RISKY_SCRIPTS = []


def _to_24h_time(time_value, ampm=None):
    """
    Convertit une heure affichée par 1xbet en 'HH:MM' 24h. 1xbet affiche parfois
    l'heure au format 12h avec un suffixe AM/PM (ex: '1:33 PM') qui était auparavant
    ignoré (seul le premier token était gardé), faisant lire '13:33' comme '01:33'.
    Le fuseau horaire de 1xbet correspond à celui de la machine locale (vérifié en
    direct) — aucun décalage à appliquer, seulement la conversion 12h -> 24h.
    """
    time_value = (time_value or '').strip()
    if not time_value or ':' not in time_value:
        return None
    h, _, m = time_value.partition(':')
    try:
        h = int(h)
    except ValueError:
        return None
    m = m.strip()
    if ampm:
        ampm = ampm.strip().upper()
    if ampm in ('AM', 'PM'):
        h = h % 12
        if ampm == 'PM':
            h += 12
    return f"{h:02d}:{m.zfill(2)}"


def compute_script_types(stats):
    """
    Retourne (scriptTypeList, total_gain_wanted) pour les scriptTypes BREAK/030/HOLD
    (pas de correspondance directe dans l'API auxotracker, cf. commentaire ci-dessus).
    stats = dict avec proba40A, svc1, ret1, svc2, ret2.
    """
    svc_avg = (stats.get('svc1', 0) + stats.get('svc2', 0)) / 2
    ret_avg = (stats.get('ret1', 0) + stats.get('ret2', 0)) / 2
    s = {
        'proba40A': stats.get('proba40A', 0),
        'svc_avg': svc_avg,
        'ret_avg': ret_avg,
        'svc1': stats.get('svc1', 0),
        'svc2': stats.get('svc2', 0),
        'ret1': stats.get('ret1', 0),
        'ret2': stats.get('ret2', 0),
    }
    script_types = []
    for st in _BASE_SCRIPTS + _RISKY_SCRIPTS:
        if _THRESHOLDS[st](s):
            script_types.append(st)
    total_gain_wanted = len(script_types) * 3.0
    config.log(
        f"ScriptTypes BREAK/030/HOLD sélectionnés ({len(script_types)}): {script_types} "
        f"[svc={svc_avg:.2f} ret={ret_avg:.2f} p40A={s['proba40A']:.4f}]",
        'info', True
    )
    return script_types, total_gain_wanted

from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

import config
from Functions import GetMatchScore, GetLigueName, Functions_stats
from Functions import OuverturePageMatch
from Functions import VerificationMatchTrouve
from Functions.DeleteBet import DeleteBet
from Functions.GetIfMatchPage import GetIfMatchPage
from Functions.GetIfNewSite import GetIfNewSite
from Functions.GetJsonData import getCompet, DispatchPerte, set1DispatchPerte
#from Functions.GetResult import GetMatchResultFromDashboard
from Functions.Managers.MatchManager import match_manager
from Functions.Managers.ScriptManager import script_manager
from Functions.UpdateMatchDone import todo
from Functions.VerificationListeMatchLive import VerificationListeMatchLive
from Functions.WaitWhileTimeAppear import WaitWhileTimeAppear
from Functions._to_remove import AddRunning
from config import site_url


def charger_matchlist_depuis_json():
    """
    Fonction pour charger la liste des matchs depuis le fichier JSON le plus récent
    
    Returns:
        list: Liste des matchs si un fichier JSON valide existe, None sinon
    """
    try:
        datafiles_path = os.path.join(config.projectPath, "DataFiles")
        if not os.path.exists(datafiles_path):
            return None

        # Rechercher tous les fichiers matchlist_*.json
        json_files = [f for f in os.listdir(datafiles_path) if f.startswith('matchlist_') and f.endswith('.json')]

        if not json_files:
            config.log("Aucun fichier JSON de matchlist trouvé", 'info', False)
            return None

        use = input('Voulez vous utiliser le json récupéré? (Y/N): ')
        config.log_clear_line()
        if use.upper() not in ['Y', 'y', 'O', 'o']:
            config.log("Utilisation de la matchlist récupérée", 'info', False)
            return None

        # Trier par date de modification (le plus récent en premier)
        json_files.sort(key=lambda x: os.path.getmtime(os.path.join(datafiles_path, x)), reverse=True)
        latest_file = os.path.join(datafiles_path, json_files[0])

        # Charger le fichier JSON
        with open(latest_file, 'r', encoding='utf-8') as json_file:
            data = json.load(json_file)

        matchlist = data.get('matches', [])

        if matchlist and len(matchlist) > 0:
            config.log(f"Matchlist chargée depuis {latest_file} - {len(matchlist)} matchs trouvés", 'info', False)
            return matchlist
        else:
            config.log(f"Fichier JSON {latest_file} existe mais est vide", 'info', False)
            return None

    except Exception as e:
        config.log(f"Erreur lors du chargement du fichier JSON: {str(e)}", 'error', False)
        return None


def traiter_matchlist(matchlist):
    goodmatch = []
    for matchItem in matchlist:
        players_name = matchItem[0]
        ligue_name = matchItem[1]
        # Récupération des stats étendues (svc, ret, proba40A) — sert au filtre
        # global config.probamini et aux scriptTypes BREAK/030/HOLD (pas de
        # correspondance directe dans l'API auxotracker, cf. compute_script_types).
        stats = Functions_stats.get_match_stats_extended(players_name[0], players_name[1])
        config.proba40A = stats['proba40A']
        script_types_legacy, _ = compute_script_types(stats)

        # Un seul appel API pour le lien Sofascore ET les scriptTypes
        # (15A/30A/40A/150/015/300/400/4015/4030/4P/5P/6P) : plus de
        # recalcul local à partir de stats génériques par joueur, tout vient
        # déjà calculé pour ce match précis (probas, edges, tightness).
        date_str = datetime.now().strftime("%Y-%m-%d")
        match_data = Functions_stats.get_match_link_and_probs(players_name[0], players_name[1], date_str)
        sofascore_link = match_data.get('sofascore_link') if match_data else None

        if match_data:
            script_types_api, api_details = Functions_stats.compute_script_types_from_match_data(match_data, ligue_name=ligue_name)
            config.log(
                f"ScriptTypes API ({getattr(config, 'SCRIPT_SELECTION_MODE', 'strict')}) "
                f"pour {players_name[0]} vs {players_name[1]}: {script_types_api} — {api_details}",
                'info', False
            )
        else:
            script_types_api = []

        # Si l'API auxotracker n'a trouvé aucun match/stat (match_data vide —
        # introuvable ou pas de tightness fiable), on désactive temporairement
        # aussi le calcul maison (BREAK/030/HOLD via svc/ret) : on ne garde que
        # ce qui a déjà été déterminé par l'API lors du classement, pas de
        # recalcul local de secours qui activerait un scriptType sans aucune
        # stat fiable derrière.
        if match_data:
            script_types = list(dict.fromkeys(script_types_api + script_types_legacy))
        else:
            script_types = []
        # On n'inclut le match que si au moins un scriptType est activé
        if not script_types:
            config.log(f"Aucun scriptType activé pour {players_name[0]} vs {players_name[1]}, match ignoré", 'warning', False)
            continue
        # Note : plus de garde-fou sur config.proba40A/config.probamini ici — ce sont les
        # scriptTypes calculés à partir des stats API (script_types non vide, déjà vérifié
        # ci-dessus) qui priment, pas le proba40A svc/ret hérité de l'ancien calcul.
        try:
            # Ajouter les informations au matchItem
            matchItem.append(config.proba40A)
            matchItem.append(sofascore_link)
            matchItem.append(script_types)
            goodmatch.append(matchItem)
        except Exception as e:
            config.log(f"Erreur lors de la construction du matchItem: {e}", 'warning', False)
    return goodmatch


def sauvegarder_matchlist_json(matchlist):
    try:
        # Créer un nom de fichier avec timestamp
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        json_filename = f"matchlist_{timestamp}.json"
        json_filepath = os.path.join(config.projectPath, "DataFiles", json_filename)

        # Créer le dossier DataFiles s'il n'existe pas
        os.makedirs(os.path.dirname(json_filepath), exist_ok=True)

        # Préparer les données à enregistrer
        data_to_save = {
            "timestamp": datetime.now().isoformat(),
            "total_matches": len(matchlist),
            "matches": matchlist
        }

        # Enregistrer dans le fichier JSON
        with open(json_filepath, 'w', encoding='utf-8') as json_file:
            json.dump(data_to_save, json_file, ensure_ascii=False, indent=2)

        config.log(f"Matchlist enregistrée dans: {json_filepath}", 'info', False)

    except Exception as e:
        config.log(f"Erreur lors de l'enregistrement de matchlist: {str(e)}", 'error', False)


def _within_first_n_games(raw_score, max_games):
    """
    Estime le numéro de jeu en cours à partir de raw_score (ex: "00(0)00(0)" ou
    "0000(0)(0)") : les jeux sont les chiffres hors parenthèses (2 chiffres par
    joueur). Retourne True si jeu_estimé <= max_games (ou si illisible, par
    prudence on refuse plutôt que d'accepter un match trop avancé).
    """
    import re
    try:
        games_str = re.sub(r'\([^)]*\)', '', raw_score or '')
        if len(games_str) < 4:
            return False
        games_p1 = int(games_str[0:2])
        games_p2 = int(games_str[2:4])
        jeu_estime = games_p1 + games_p2 + 1
        return jeu_estime <= max_games
    except Exception:
        return False


def _truncate_for_oneline(text, max_len=45):
    """
    Tronque un message pour qu'il tienne sur une seule ligne d'écran, quelle que soit la
    largeur du terminal. Nécessaire pour tout message suivi d'un config.log_clear_line() :
    celui-ci ne remonte que d'1 ligne "logique" via \\x1b[1A -- si le texte a wrappé sur 2+
    lignes d'écran (fenêtre Terminal.app étroite, ex. 80 colonnes par défaut), l'effacement
    ne récupère que la dernière et laisse un résidu qui s'accumule à chaque passage de scan
    (constaté le 2026-11-19 sur les noms de ligue longs, ex. "challenger. champaign. double.
    dur intérieur (en salle)").
    """
    return text if len(text) <= max_len else text[:max_len - 1].rstrip() + '…'


_last_scan_status = None


def _print_scan_status(text, color=''):
    """
    Affiche un statut de scan, mais seulement s'il diffère du précédent -- évite
    d'empiler indéfiniment la même ligne ("Aucun match trouvé...", un même nom de ligue)
    à chaque passage de scan. Repli sur une vraie ligne (avec \\n) plutôt qu'un \\r
    auto-écrasant sur la même ligne : ce dernier s'est révélé peu fiable selon le terminal
    (le \\r était visiblement traduit en retour à la ligne complet dans la fenêtre
    Terminal.app native utilisée pour lancer chaque bot, constaté le 2026-11-19) -- la
    déduplication protège du même problème (lignes qui s'accumulent) sans dépendre de ce
    que fait le terminal avec les caractères de contrôle.
    """
    global _last_scan_status
    truncated = _truncate_for_oneline(text, 100)
    if truncated == _last_scan_status:
        return
    _last_scan_status = truncated
    sys.stdout.write(f'{color}{truncated}{config.RESET}\n')
    sys.stdout.flush()


def _match_owned_by_live_other_instance(matchname):
    """
    True si `matchname` a été engagé par une AUTRE instance (script_num différent) de la
    même famille (ex: 1530A-1 vs 1530A-2), ET que cette instance est actuellement vivante.

    La table `running` (RedisIPC) qui sert à détecter un "match interrompu à reprendre"
    (get_interrupted_match) est indexée par script_type SEUL, sans matchname ni notion de
    process -- elle ne peut donc pas distinguer "MON match interrompu par un crash" du
    "match ACTIF de l'autre instance de ma famille" dès que les deux process piochent dans
    le même pool de scriptTypes (ce qui est le cas : rien ne partitionne 1530A-1 et
    1530A-2). Constaté le 2026-11-19 : 1530A-2 "reprenait" le match en cours de 1530A-1.
    On vérifie donc explicitement le vrai propriétaire via matches.db (script_num, cf.
    MatchManager.add_match) avant d'accepter une reprise.
    """
    from Functions.Managers.MatchManager import match_manager
    owner_num = match_manager.get_match_owner_script_num(matchname)
    if owner_num is None or owner_num == config.script_num:
        return False
    other_script_id = f"{config.bot_family}-{owner_num}"
    for script_id, _start, _beat, _status, pid in script_manager.get_running_scripts():
        if script_id == other_script_id:
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False
    return False


def _get_valid_scripttypes_for_match(match_id):
    """
    Lecture pure (pas d'effet de bord) : renvoie les scriptTypes calculés au classement
    (API auxotracker) pour ce match, filtrés selon config.bot_family. Utilisée pour
    décider AVANT de naviguer si un match vaut la peine d'être ouvert (éviter une
    navigation + attente pour un match qu'on rejettera de toute façon).
    """
    from Functions.Managers.MatchManager import match_manager
    _script_cfg = match_manager.get_match_script_config(match_id)
    _new_list = _script_cfg.get('script_types', []) if _script_cfg else []
    if config.bot_family == '1530A':
        _new_list = [st for st in _new_list if st in config.VALID_SCRIPTTYPES_1530A]
    elif config.bot_family == '456P':
        _new_list = [st for st in _new_list if st in config.VALID_SCRIPTTYPES_456P]
    elif config.bot_family == '15V1':
        _new_list = [st for st in _new_list if st in config.VALID_SCRIPTTYPES_15V1]
    elif config.bot_family == '15V2':
        _new_list = [st for st in _new_list if st in config.VALID_SCRIPTTYPES_15V2]
    elif config.bot_family == '153040':
        _new_list = [st for st in _new_list if st in config.VALID_SCRIPTTYPES_153040]
    return _new_list


# Matchs interrompus dont la reprise a déjà été tentée dans ce process (cf. rechercheDeMatch).
_resume_attempted = set()


def _family_scripttypes():
    """ScriptTypes gérés par le bot en cours (config.bot_family)."""
    if config.bot_family == '1530A':
        return config.VALID_SCRIPTTYPES_1530A
    if config.bot_family == '456P':
        return config.VALID_SCRIPTTYPES_456P
    if config.bot_family == '15V1':
        return config.VALID_SCRIPTTYPES_15V1
    if config.bot_family == '15V2':
        return config.VALID_SCRIPTTYPES_15V2
    if config.bot_family == '153040':
        return config.VALID_SCRIPTTYPES_153040
    return set()


def _load_dynamic_scripttypes(match_id, only=None):
    """
    Charge config.scriptTypeList depuis les scriptTypes calculés au classement (API
    auxotracker) pour ce match, filtrés selon config.bot_family — priment toujours sur
    la liste statique (config.scriptTypeListX), pas de fallback : si aucun scriptType
    dynamique n'est disponible/valide pour ce bot, on ne parie pas sur ce match plutôt
    que de retomber sur un défaut arbitraire.

    `only` : reprise d'un match interrompu — on ne relance que les scriptTypes prévus
    au départ (copiés dans matches à l'engagement) ET encore en cours dans la table
    running (un scriptType y repasse à 0 dès qu'il atteint son objectif).
    """
    if only is not None:
        planned = _get_valid_scripttypes_for_match(match_id)
        _new_list = [st for st in only if st in _family_scripttypes()]
        if planned:
            _new_list = [st for st in _new_list if st in planned]
    else:
        _new_list = _get_valid_scripttypes_for_match(match_id)
    # Respecte l'ordre du tableau modèle (config.SCRIPTTYPE_ORDER_1530A) au lieu de
    # l'ordre arbitraire renvoyé par l'API/DB lors du classement — couvre aussi la
    # règle "15A toujours après 300/030" (déjà respectée par cet ordre modèle).
    if config.bot_family == '1530A':
        order = config.SCRIPTTYPE_ORDER_1530A
        _new_list = sorted(_new_list, key=lambda st: order.index(st) if st in order else len(order))
    config.scriptTypeList = _new_list
    for st in _new_list:
        if st not in config.winmatch:
            config.winmatch[st] = 0
        if st not in config.global_match_win:
            config.global_match_win[st] = 0.0
        config.ScriptConfig(st)
    if _new_list:
        if config.bot_family == '456P':
            config.total_gain_wanted = len(_new_list) * 3.0
        config.log(
            f"ScriptTypes chargés pour {match_id}: {config.scriptTypeList} "
            f"→ objectif {config.total_gain_wanted}€",
            'success', True
        )
    else:
        config.log(
            f"Aucun scriptType dynamique valide pour {match_id} "
            f"(bot_family={config.bot_family}) — pas de pari sur ce match",
            'warning', True
        )
    return bool(_new_list)


# NB (2026-08-26) : getMatchList() en JS remonte maintenant `rawScore`, le texte brut
# complet du conteneur `.ui-game-scores` (jeux + points, ex "00(0)00(0)") — exactement
# ce que lisait l'ancien Selenium (bet_item.find_elements(By.CLASS_NAME, 'ui-game-scores').text)
# et comparait à config.score_to_start. On réutilise donc directement config.score_to_start
# ici, pas de whitelist bridge séparée : un match n'est éligible que si les JEUX sont à 0-0
# (début de set), pas seulement si le point en cours est dans les tout premiers.


def _bridge_recherche_match():
    """Version bridge de rechercheDeMatch — pas de Selenium."""
    from websocket_server import bridge
    from Functions.Managers.MatchManager import match_manager
    from Functions._to_remove import AddRunning

    # Affichage : le détail de ce qui est juste "en cours de vérification" (ligue, match
    # regardé, raison de rejet) ne s'affiche qu'en devMode (type 'debug', cf. config.log)
    # -- invisible et donc jamais accumulé par défaut, sans dépendre d'aucun caractère de
    # contrôle terminal (\r/\x1b[1A se sont révélés peu fiables selon le terminal -- le \r
    # était par ex. traduit en retour à la ligne complet dans la fenêtre Terminal.app
    # native utilisée pour lancer chaque bot, constaté le 2026-11-19). Seul un résultat
    # qui doit RESTER visible par défaut (match trouvé, résumé "aucun match") utilise
    # _print_scan_status, qui dédoublonne par rapport au tout dernier statut affiché.
    # force=True (2026-11-06) : navigue vers la même URL à chaque tentative, donc
    # sans ça aucun vrai rechargement n'a jamais lieu après le premier appel (cf.
    # service_worker.js) -- si 1xBet affiche un autre contenu (foot, basket) sur
    # cette même URL (SPA), la page restait figée dessus indéfiniment.
    bridge.navigate(config.site_url, force=True)
    time.sleep(2)
    leagues = bridge.get_match_list()  # service worker attend que la page soit chargée
    if not leagues:
        _print_scan_status('ligues introuvables!', config.YELLOW)
        return False

    config.log(f'ligues trouvées! ({len(leagues)})', 'debug', False, 2, False)

    for league in leagues:
        ligue_name = league.get('leagueName', '')
        config.ligue_name = ligue_name
        if not ligue_name:
            continue
        config.log(ligue_name, 'debug', False, 2, False)

        if not getCompet():
            continue

        for match in league.get('matches', []):
            url = match.get('url', '')
            score = (match.get('score') or '').replace('\n', '').strip()
            raw_score = (match.get('rawScore') or '').replace('\n', '').strip()
            has_ball = match.get('hasBall', False)
            p1 = match.get('p1') or ''
            p2 = match.get('p2') or ''

            config.log(f'{p1} vs {p2} — {score}', 'debug', False, 3, False)

            # Extraire l'ID du match depuis l'URL (fait avant le filtre score_to_start pour
            # pouvoir vérifier si ce match est déjà dans matches_todo, cf. ci-dessous).
            try:
                url_clean = url.replace('?platform_type=desktop', '').replace('?platform_type=mobile', '')
                parts = url_clean.split('-')
                newmatch_id = parts[-3] + '-' + parts[-2] + '-' + parts[-1]
            except Exception:
                config.log('Impossible de lire ID match!', 'debug', False, 4, False)
                continue

            if match_manager.match_exists(newmatch_id):
                continue

            # Vérifier AVANT de naviguer qu'un scriptType exploitable existe pour ce
            # match (calculé au classement via l'API auxotracker, filtré par
            # bot_family) — sinon inutile d'ouvrir la page pour le rejeter juste après
            # (perte de temps observée : navigation + attente puis rejet systématique).
            # Score/balle évalués ici pour ne lancer le classement à la volée (appels
            # API stats, plusieurs secondes) que sur un match réellement jouable.
            within_first_5 = _within_first_n_games(raw_score, 5)
            score_ok = has_ball and (raw_score in config.score_to_start or within_first_5)
            if not _get_valid_scripttypes_for_match(newmatch_id):
                classe = score_ok and _classer_match_a_la_volee(p1, p2, ligue_name, newmatch_id)
                if not classe:
                    continue

            # Même vérification que l'ancien Selenium : le texte brut du conteneur
            # ui-game-scores (jeux+points) doit correspondre à une entrée de
            # config.score_to_start (donc jeux à 0-0), et un service doit être en cours —
            # SAUF si ce match est dans ses 5 premiers jeux (la logique nextBet/
            # looking_game de FirstGameBet.py sait déjà viser le jeu suivant si on n'est
            # pas pile à 0-0, mais au-delà de 5 jeux on a trop raté le début pour cibler
            # correctement le bon jeu).
            # La balle de service est exigée dans les deux cas : un match pas encore
            # commencé affiche aussi "00(0)00(0)" (0 jeu, donc "dans les 5 premiers")
            # et était accepté sans balle, alors qu'il pouvait démarrer bien plus tard.
            if not score_ok:
                continue
            if within_first_5 and raw_score not in config.score_to_start:
                config.log(f'Match déjà en cours (5 premiers jeux) mais scriptType exploitable, accepté ({raw_score})', 'success', False, 4, False)

            config.log('Match OK — navigation', 'success', False, 4, False)
            config.newmatch = newmatch_id
            # Le lien vient de la page desktop — reconstruire l'URL mobile avant de naviguer
            # (comportement déjà présent dans le code Selenium d'origine, cf. VerificationMatchTrouve.py).
            mobile_url = url.replace('?platform_type=desktop', '').replace('?platform_type=mobile', '')
            mobile_url += '?platform_type=mobile'
            bridge.navigate(mobile_url)
            time.sleep(3)

            # Vérifier que le score est bien lisible (confirme le layout mobile) avant de
            # s'engager sur ce match — sinon abandonner plutôt que de boucler indéfiniment
            # sur une page où le score ne se lit jamais (observé le 2026-08-25).
            score_readable = False
            for _ in range(5):
                state = bridge.get_state()
                if state.get('score'):
                    score_readable = True
                    break
                time.sleep(1)
            if not score_readable:
                config.log('Score toujours illisible, match ignoré', 'debug', False, 4, False)
                continue

            try:
                AddRunning.main(config.script_num, config.running_file_name)
            except Exception:
                pass
            if not _load_dynamic_scripttypes(config.newmatch):
                # Aucun scriptType exploitable pour ce match (jamais classé, ou classé
                # mais sans scriptType valide pour ce bot) — ne pas s'y engager, sinon le
                # bot reste bloqué dessus indéfiniment (scriptTypeList vide = boucle à
                # vide dans Functions_431a.all_script, jamais de sortie).
                config.log(f'{config.newmatch} sans scriptType exploitable, ignoré', 'debug', False, 4, False)
                continue
            config.match_found = True
            return True

    _print_scan_status('Aucun match trouvé, nouvelle tentative...', config.YELLOW)
    return False


def rechercheDeMatch(driver):
    config.error = False
    config.log("-" * 60, "title", False, False, False)
    config.log(' RECHERCHE DE MATCH', 'title', False, False, False)
    config.log("-" * 60, "title", False, False, False)
    config.match_found = False

    from Functions.BridgeAdapter import bridge_active
    if bridge_active():
        from websocket_server import bridge
        from Functions.Managers.MatchManager import match_manager
        while not config.match_found and not config.error:
            if config.in_stat and (
                    not config.last_classement or config.last_classement != datetime.now().strftime("%Y-%m-%d")):
                try:
                    classementeDeMatch(driver, False)
                except Exception as e:
                    # Le classement est une optimisation (priorisation des matchs), pas un
                    # prérequis — un échec ne doit pas empêcher la recherche de match en direct.
                    config.log(f'[Bridge] classementeDeMatch échoué, ignoré: {e}', 'warning', False)
                    config.last_classement = datetime.now().strftime("%Y-%m-%d")
            # config.bot_family (clé de famille stable), pas config.scriptType : ce dernier
            # reste collé au dernier marché pariè du match précédent (muté par chaque
            # config.switchScript pendant le pari) -- vérifier contre lui faisait attendre
            # -2 un script_type au hasard qu'1 n'avait peut-être jamais enregistré, bloquant
            # indéfiniment "en attente des scripts précédents" (constaté le 2026-11-19).
            script_manager.check_previous_scripts(config.bot_family, config.script_num)
            # Match interrompu (bot crashé/tué en plein match : la table running est
            # restée à 1) : on le rouvre pour le reprendre au lieu de l'abandonner avec
            # ses pertes en cours. Le bouton "Vider running" du dashboard annule la reprise.
            from Functions import RedisIPC
            interrupted = RedisIPC.get_interrupted_match(_family_scripttypes())
            if interrupted and _match_owned_by_live_other_instance(interrupted[0]):
                # Pas MON match interrompu -- celui d'une autre instance vivante de la
                # même famille, cf. _match_owned_by_live_other_instance.
                interrupted = None
            if interrupted and interrupted[0] not in _resume_attempted and not GetIfMatchPage(driver):
                # Une seule tentative par match et par process : si le match est fini
                # côté 1xBet, sa page n'existe plus et on ne doit pas y renaviguer en boucle.
                _resume_attempted.add(interrupted[0])
                resume_url = match_manager.get_match_url(interrupted[0])
                if resume_url:
                    resume_url = resume_url.split('?')[0] + '?platform_type=mobile'
                    config.log(f'Reprise du match interrompu {interrupted[0]} : {resume_url}', 'warning', False)
                    bridge.navigate(resume_url)
                    time.sleep(3)
                else:
                    config.log(f'Match interrompu {interrupted[0]} : URL inconnue, ouvrir sa page manuellement pour le reprendre', 'warning', False)
            # Déjà sur une page de match ? (match ouvert avant le démarrage du script)
            if GetIfMatchPage(driver):
                # Forcer le mode mobile avant de continuer, comme le fait déjà
                # _bridge_recherche_match() une fois un match trouvé — sinon les lectures
                # DOM mobile_site (score, jeu, mise, etc.) échouent si le match a été
                # ouvert manuellement en desktop.
                current_url = (bridge.get_state() or {}).get('url', '') or ''
                if current_url and '?platform_type=mobile' not in current_url:
                    mobile_url = current_url.replace('?platform_type=desktop', '').replace('?platform_type=mobile', '')
                    mobile_url += '?platform_type=mobile'
                    bridge.navigate(mobile_url)
                    time.sleep(3)
                result = VerificationMatchTrouve.newmatchFromUrl(driver)
                # Le match déjà ouvert peut être celui qu'on vient tout juste de terminer
                # (objectif atteint) — le navigateur reste sur sa page tant qu'on ne navigue
                # pas ailleurs. Sans cette vérification, la boucle ré-accepte indéfiniment
                # ce même match terminé au lieu de repartir sur une vraie recherche.
                resuming = bool(result[0] and interrupted and interrupted[0] == result[1])
                if result[0] and not resuming and match_manager.match_exists(result[1]):
                    config.log('Match (déjà ouvert) déjà parié, nouvelle recherche', 'warning', False)
                    result = [False, result[1]]
                if result[0]:
                    config.newmatch = result[1]
                    if resuming:
                        config.log(f'Reprise de {config.newmatch} (scriptTypes non terminés : {interrupted[1]})', 'success', False)
                    config.resume_match = resuming
                    if _load_dynamic_scripttypes(config.newmatch, interrupted[1] if resuming else None):
                        config.match_found = True
                        try:
                            from Functions._to_remove import AddRunning
                            AddRunning.main(config.script_num, config.running_file_name)
                        except Exception:
                            pass
                        return True
                    # Aucun scriptType exploitable pour ce match (déjà ouvert) — ne pas
                    # s'y engager, on retombe sur la recherche normale ci-dessous.
                    config.log(f'{config.newmatch} (déjà ouvert) sans scriptType exploitable, nouvelle recherche', 'warning', False)
            DeleteBet(driver)
            if not _bridge_recherche_match():
                import time as _t; _t.sleep(5)
        return config.match_found

    while not config.match_found and not config.error:
        if config.in_stat and (
                not config.last_classement or config.last_classement != datetime.now().strftime("%Y-%m-%d")):
            config.log("Classement différent du dernier run, recherche de nouveaux matchs", 'info', True)
            classementeDeMatch(driver, False)

        logline = 0
        print('test error', config.error)
        config.match_found = GetIfMatchPage(driver)
        page_de_match = config.match_found
        if not config.match_found and float(config.perte) > 0:
            if config.scriptType == '1SET':
                set1DispatchPerte()
            else:
                DispatchPerte()
        # SCRIPT RECHERCHE DE MATCH
        # EST CE QUE LE SCRIPT PEUT DÉMARRER? (NUM SCRIPT PRECEDENT EN COURS)
        script_manager.check_previous_scripts(config.scriptType, config.script_num)
        # VERIFICATION SI PAGE DE LIST LIVE"""
        """if not VerificationListeMatchLive(driver):
            config.log("PAGE VIDE", 'error', True)
            driver.get(config.site_url)
            return False"""
        if config.site_type == 'mobile_site':
            config.site_type = 'new_site'
            DeleteBet(driver)
            config.site_type = 'mobile_site'
       
        try:
            # RECUPERATION DES LIGUES EN COURS
            config.log('Récupération des ligues', 'info', False, 1, show_script_type=False)
            logline += 1
            bet_list_ligue = driver.find_elements(By.CLASS_NAME,
                                                  config.classes['dashboard_champ'][config.site_type])

        except:
            config.log('ligues introuvables!', 'warning', True, 2, False)
            logline += 3
            config.log_clear_line(logline)
            return False
        else:
            print('#3TFRTYH2', config.error)
            config.log('ligues trouvées!', 'success', True, 2, False)
            # POUR CHAQUE LIGUE RÉCUPÉRÉE
            for bet_ligue in bet_list_ligue:
                logligueline = 0
                # ON RÉCUPÈRE LE NOM DE LA LIGUE
                config.ligue_name = GetLigueName.main(bet_ligue)
                # EN CAS D'ERREUR
                if not config.ligue_name:
                    config.log('nom ligues introuvalbe!', 'warning', True, 2, False)
                    config.error = False
                    config.log_clear_line(logligueline)
                    continue
                # ON VÉRIFIE QUE LA COMPET EST JOUABLE
                config.log(config.ligue_name, 'info', False, 2, False)
                logligueline += 1

                if getCompet():
                    # ON RÉCUPÈRE LES MATCHS DE LA LIGUE
                    try:
                        config.log('Récupération des matchs', 'info', False, 3, False)
                        logligueline += 1

                        bet_items = bet_ligue.find_elements(By.CLASS_NAME,
                                                            config.classes['dashboard_champ_matchlist'][
                                                                config.site_type])
                    except:
                        config.log('Listes des matchs introuvables!', 'warning', True, 3, False)
                        config.log_clear_line(logligueline)
                        # s'il y une erreur on passe au suivant
                        continue
                    else:
                        if len(bet_items) <= 0:
                            config.log('Listes des matchs introuvables!', 'warning', True, 3, False)
                            config.log_clear_line(logligueline)
                            continue  # SI AUCUN MATCHS RÉCUPÉRÉS ON PASSE AU SUIVANT
                        for bet_item in bet_items:
                            # Compteur propre à CE match : les lignes qui décrivent son
                            # traitement s'effacent dès qu'il est rejeté, sans polluer
                            # logligueline (qui ne doit contenir que les lignes de la
                            # ligue elle-même, effacées uniquement en fin de ligue).
                            logmatchline = 0
                            try:
                                config.log('On récupère le nom des joueurs', 'info', False, 3, False)
                                logmatchline += 1

                                div_bet_player = bet_item.find_element(By.CLASS_NAME, config.classes[
                                    'dashboard_champ_match_teams_name'][
                                    config.site_type])
                            except:
                                config.log('Impossible de récpérer les joueurs!', 'warning', True, 3, False)
                                logmatchline += 1
                                config.log_clear_line(logmatchline)
                                continue
                            else:
                                if div_bet_player:
                                    div_bet_player = div_bet_player.text.split('\n')
                                    config.log(str(div_bet_player), 'info', False, 3, False)
                                    logmatchline += 1

                                try:
                                    # on récupère le score
                                    div_bet_score = bet_item.find_elements(By.CLASS_NAME, config.classes[
                                        'dashboard_champ_match_teams_score'][
                                        config.site_type])
                                except:

                                    config.log('Impossible de récupérer le score!', 'warning', True, 4)
                                    logmatchline += 1
                                    config.log_clear_line(logmatchline)
                                    continue
                                else:
                                    # si le score est récupéré
                                    if len(div_bet_score) <= 0:
                                        config.log('Pas de score!', 'warning', True, 4, False)
                                        logmatchline += 1
                                        config.log_clear_line(logmatchline)
                                        continue
                                    # on le vérifie
                                    config.log('Vérification du score!', 'info', False, 4, False)
                                    logmatchline += 1

                                    bet_score = GetMatchScore.main(div_bet_score[0],
                                                                   config.score_to_start)
                                    if bet_score:  # SI LE MATCH EST PRET
                                        config.log('Score OK', 'info', False, 4, False)
                                        logmatchline += 1

                                        # ON VERIFIE QU'IL N'A PAS DÉJA ÉTÉ PARIÉ
                                        config.newmatch = VerificationMatchTrouve.main(driver, bet_item,
                                                                                       config.matchlist_file_name)
                                        if config.site_type == 'mobile_site':
                                            config.site_type = 'new_site'
                                            DeleteBet(driver)
                                            config.site_type = 'mobile_site'
                                        if config.newmatch[0]:
                                            print('#3TFYH', config.error)
                                            if OuverturePageMatch.main(bet_item, config.script_num,
                                                                       config.newmatch[1],
                                                                       config.running_file_name,
                                                                       config.matchlist_file_name):
                                                config.newmatch = config.newmatch[1]
                                                config.match_found = True
                                                config.log_clear_line(logligueline)
                                                break
                                            else:
                                                config.log_clear_line(logmatchline)
                                                continue
                                    else:
                                        config.log('Score NOT OK', 'warning', False, 4, False)
                                        #config.log('WIN MATCH', GetMatchResultFromDashboard(
                                        div_bet_score[0].get_attribute('innerHTML')
                                        logmatchline += 1
                                        config.log_clear_line(logmatchline)
                                        continue

                if config.match_found:
                    AddRunning.main(config.script_num, config.running_file_name)
                    break
                config.log_clear_line(logligueline)

        if not config.match_found:
            config.log_clear_line(logline)
            config.log('PAS DE MATCH TROUVE!', 'warning', False, 2, False)
            driver.get(config.site_url)
            time.sleep(5)
            config.log_clear_line()
        else:
            print('get mobile url')
            get_url = driver.current_url
            get_url = get_url.replace('?platform_type=mobile', '')
            get_url += '?platform_type=mobile'
            driver.get(get_url)
            print(get_url)
            print('MATCH TROUVE!')
            # Charger les scriptTypes calculés au classement pour ce match — priment
            # toujours sur la liste statique (config.scriptTypeListX), pas de fallback :
            # si aucun scriptType dynamique n'est disponible/valide pour ce bot, on ne
            # parie pas sur ce match plutôt que de retomber sur un défaut arbitraire.
            _script_cfg = match_manager.get_match_script_config(config.newmatch)
            _new_list = _script_cfg.get('script_types', []) if _script_cfg else []
            if config.bot_family == '1530A':
                _new_list = [st for st in _new_list if st in config.VALID_SCRIPTTYPES_1530A]
            elif config.bot_family == '456P':
                _new_list = [st for st in _new_list if st in config.VALID_SCRIPTTYPES_456P]
            elif config.bot_family == '15V1':
                _new_list = [st for st in _new_list if st in config.VALID_SCRIPTTYPES_15V1]
            elif config.bot_family == '15V2':
                _new_list = [st for st in _new_list if st in config.VALID_SCRIPTTYPES_15V2]
            elif config.bot_family == '153040':
                _new_list = [st for st in _new_list if st in config.VALID_SCRIPTTYPES_153040]
            config.scriptTypeList = _new_list
            for st in _new_list:
                if st not in config.winmatch:
                    config.winmatch[st] = 0
                if st not in config.global_match_win:
                    config.global_match_win[st] = 0.0
                config.ScriptConfig(st)
            if _new_list:
                # config.total_gain_wanted (objectif global) n'est plus utilisé pour l'arrêt
                # par aucune famille de bot (1530A/431a et 456P/15V1 s'arrêtent désormais
                # purement par scriptType individuel) — recalculé ici uniquement pour
                # l'affichage du log ci-dessous.
                if config.bot_family == '456P':
                    config.total_gain_wanted = len(_new_list) * 3.0
                config.log(
                    f"ScriptTypes chargés pour {config.newmatch}: {config.scriptTypeList} "
                    f"→ objectif {config.total_gain_wanted}€",
                    'success', True
                )
            else:
                config.log(
                    f"Aucun scriptType dynamique valide pour {config.newmatch} "
                    f"(bot_family={config.bot_family}) — pas de pari sur ce match",
                    'warning', True
                )
            logline += 3
            config.log_clear_line(logline)
            time.sleep(3)
        # FIN# VERIFICATION SI PAGE DE MATCH LIVE
    return config.match_found


def rechercheDeMatch1set(driver):
    config.error = False
    # config.log(' RECHERCHE DE MATCH', 'title', False)
    config.match_found = False
    # config.init_variable()
    config.match_found = GetIfMatchPage(driver)
    if not config.match_found and float(config.perte) > 0:
        if config.scriptType == '1SET':
            set1DispatchPerte()
        else:
            DispatchPerte()
    # config.match_found = False
    # SCRIPT RECHERCHE DE MATCH
    # EST CE QUE LE SCRIPT PEUT DÉMARRER? (NUM SCRIPT PRECEDENT EN COURS)
    script_manager.check_previous_scripts(config.scriptType, config.script_num)
    # VERIFICATION SI PAGE DE LIST LIVE"""
    """if not VerificationListeMatchLive(driver):
        config.log("PAGE VIDE", 'error', True)
        driver.get(config.site_url)
        return False"""
    try:
        # RECUPERATION DES LIGUES EN COURS
        # config.log(' Récupération des ligues', 'info', True, 1)
        bet_list_ligue = driver.find_elements(By.CLASS_NAME,
                                              'dashboard-champ')
    except:
        config.log('ligues introuvables!', 'warning', True, 2)
        return False
    else:
        config.log('ligues trouvées!', 'success', True, 2)
        # POUR CHAQUE LIGUE RÉCUPÉRÉE
        for bet_ligue in bet_list_ligue:
            # ON RÉCUPÈRE LE NOM DE LA LIGUE
            config.ligue_name = GetLigueName.main(bet_ligue)
            # EN CAS D'ERREUR
            if not config.ligue_name:
                config.log('nom ligues introuvalbe!', 'warning', False, 2)
                # config.log_clear_line()
                config.error = False
                continue
            # ON VÉRIFIE QUE LA COMPET EST JOUABLE
            config.log(' ' + config.ligue_name, 'info', False, 2)
            # ON RÉCUPÈRE LES MATCHS DE LA LIGUE
            if getCompet():
                try:
                    config.log('Récupération des matchs', 'info', False, 3)
                    # config.log_clear_line()
                    bet_items = bet_ligue.find_elements(By.CLASS_NAME,
                                                        'dashboard-champ__game')
                except:
                    config.log('Listes des matchs introuvables!', 'warning', False, 3)
                    # s'il y une erreur on passe au suivant
                    continue
                else:
                    if len(bet_items) <= 0:
                        config.log('Listes des matchs introuvables!', 'warning', False, 3)
                        # s'il y une erreur on passe au suivant
                        # config.log_clear_line(2)
                        continue  # SI AUCUN MATCHS RÉCUPÉRÉS ON PASSE AU SUIVANT
                    for bet_item in bet_items:
                        try:
                            config.log('On récupère le nom des joueurs', 'info', False, 3)
                            # config.log_clear_line()
                            div_bet_player = bet_item.find_element(By.CLASS_NAME, 'ui-team-scores__teams')
                        except:
                            config.log('Impossible de récpérer les joueurs!', 'warning', False, 3)
                            # config.log_clear_line()
                            continue
                        else:
                            if div_bet_player:
                                div_bet_player = div_bet_player.text.split('\n')
                                config.log(str(div_bet_player), 'info', False, 3)
                                # config.log_clear_line()
                            try:
                                # on récupère le score
                                div_bet_score = bet_item.find_elements(By.CLASS_NAME,
                                                                       'ui-game-scores')
                            except:

                                config.log('Impossible de récupérer le score!', 'warning', False, 4)
                                time.sleep(2)
                                # config.log_clear_line()
                                continue
                            else:
                                # si le score est récupéré
                                if len(div_bet_score) <= 0:
                                    config.log('Pas de score!', 'warning', False, 4)
                                    time.sleep(2)
                                    # config.log_clear_line()
                                    continue
                                # on le vérifie
                                config.log('Vérification du score!', 'info', False, 4)
                                # config.log_clear_line()
                                bet_score = GetMatchScore.set1main(div_bet_score[0],
                                                                   config.score_to_start)

                                try:
                                    div_bet_cote = bet_item.find_element(By.CLASS_NAME,
                                                                         'dashboard-markets__group')
                                    btn_cote = div_bet_cote.find_elements(By.CLASS_NAME, 'dashboard-markets__market')
                                    cotev1 = float(btn_cote[0].text)
                                    print('cote v1', cotev1)
                                    cotev2 = float(btn_cote[2].text)
                                    print('cote v2', cotev2)
                                except Exception as e:
                                    print(f'erreur de cote {e}')
                                    continue
                                else:
                                    if cotev1 > 1.1 and cotev1 < 1.4:
                                        config.win_type = 'V1'
                                        if 'femmes' in config.ligue_name:
                                            config.win_type = 'V2'
                                        config.cote_base = 1.3
                                        config.ligue_name = config.ligue_name + ' ' + str(config.cote_base)
                                    elif cotev1 > 1.4 and cotev1 < 1.7:
                                        config.win_type = 'V1'
                                        if 'femmes' in config.ligue_name:
                                            config.win_type = 'V2'
                                        config.cote_base = 1.5
                                        config.ligue_name = config.ligue_name + ' ' + str(config.cote_base)
                                    elif cotev1 > 1.7 and cotev1 < 1.9:
                                        config.win_type = 'V1'
                                        if 'femmes' in config.ligue_name:
                                            config.win_type = 'V2'
                                        config.cote_base = 1.8
                                        config.ligue_name = config.ligue_name + ' ' + str(config.cote_base)
                                    elif cotev2 > 1.1 and cotev2 < 1.4:
                                        config.cote_base = 1.3
                                        config.ligue_name = config.ligue_name + ' ' + str(config.cote_base)
                                        config.win_type = 'V2'
                                        if 'femmes' in config.ligue_name:
                                            config.win_type = 'V1'
                                    elif cotev2 > 1.4 and cotev2 < 1.7:
                                        config.cote_base = 1.5
                                        config.ligue_name = config.ligue_name + ' ' + str(config.cote_base)
                                        config.win_type = 'V2'
                                        if 'femmes' in config.ligue_name:
                                            config.win_type = 'V1'
                                    elif cotev2 > 1.7 and cotev2 < 1.9:
                                        config.cote_base = 1.8
                                        config.ligue_name = config.ligue_name + ' ' + str(config.cote_base)
                                        config.win_type = 'V2'
                                        if 'femmes' in config.ligue_name:
                                            config.win_type = 'V1'      

                                    else:
                                        continue
                                if bet_score:  # SI LE MATCH EST PRET

                                    config.log('Score ok', 'info', False, 4)
                                    # config.log_clear_line()
                                    # ON VERIFIE QU'IL N'A PAS DÉJA ÉTÉ PARIÉ
                                    if config.site_type == 'mobile_site':
                                        config.site_type = 'new_site'
                                        DeleteBet(driver)
                                        config.site_type = 'mobile_site'

                                    config.newmatch = VerificationMatchTrouve.main(driver, bet_item,
                                                                                   config.matchlist_file_name)
                                    if config.newmatch[0]:
                                        if OuverturePageMatch.main(bet_item, config.script_num,
                                                                   config.newmatch[1],
                                                                   config.running_file_name,
                                                                   config.matchlist_file_name):
                                            config.newmatch = config.newmatch[1]
                                            config.log(config.newmatch, 'info', False, 4)
                                            config.match_found = True
                                            break
                                        else:
                                            continue
                                else:
                                    config.log('Score NOT ok', 'warning', False, 4)
                                    config.log_clear_line()
            config.log_clear_line()
            if config.match_found:
                AddRunning.main(config.script_num, config.running_file_name)
                break

    if not config.match_found:
        config.log('PAS DE MATCH TROUVE!', 'warning', True, 2)
        # config.log_clear_line(3)
        driver.get(config.site_url)
        time.sleep(5)
    else:
        get_url = driver.current_url
        get_url = get_url.replace('?platform_type=mobile', '')
        get_url += '?platform_type=mobile'
        driver.get(get_url)
        config.log('MATCH TROUVE!', 'success', False, 2)
        time.sleep(5)
    # FIN# VERIFICATION SI PAGE DE MATCH LIVE
    # END SCRIPT RECHERCHE DE MATCHs
    return config.match_found


def rechercheDeMatchNBA(driver):
    config.error = False
    print('RECHERCHE DE MATCH NBA')
    config.match_found = False
    while not config.match_found and not config.error:
        print('test error innit ')
        config.init_variable()
        """On vérifie si c'est la page d'un match """
        config.match_found = GetIfMatchPage(driver)
        # SCRIPT RECHERCHE DE MATCH
        # EST CE QUE LE SCRIPT PEUT DÉMARRER? (NUM SCRIPT PRECEDENT EN COURS)
        script_manager.check_previous_scripts(config.scriptType, config.script_num)
        # VERIFICATION SI PAGE DE LIST LIVE"""
        if not VerificationListeMatchLive(driver):
            current_frame = inspect.currentframe()
            if current_frame:
                config.log(
                    f'Error in file {inspect.getfile(current_frame)} at line {current_frame.f_lineno} in function {current_frame.f_code.co_name}',
                    'error', True)
            else:
                config.log('Error in VerificationListeMatchLive', 'error', True)
            print("PAGE VIDE")
            driver.get('https://1xbet.com/fr/live/basketball/')
            return False
        # RECUPERATION DES LIGUES EN COURS
        bet_list_ligue = driver.find_elements(By.CLASS_NAME,
                                              'dashboard-champ-content')
        # POUR CHAQUE LIGUE RÉCUPÉRÉE
        for bet_ligue in bet_list_ligue:
            # ON RÉCUPÈRE LE NOM DE LA LIGUE
            config.ligue_name = GetLigueName.main(bet_ligue)
            print(config.ligue_name)
            # EN CAS D'ERREUR
            if not config.ligue_name:
                config.error = False
                break
            # ON VÉRIFIE QUE LA COMPET EST JOUABLE
            x = True
            if x:
                print('get comp')
                # ON RÉCUPÈRE LES MATCHS DE LA LIGUE
                try:
                    bet_items = bet_ligue.find_elements(By.CLASS_NAME,
                                                        'c-events-scoreboard__item')
                except:
                    print(' c-events-scoreboard__item')
                    # s'il y une erreur on passe au suivant
                    continue
                else:
                    if len(bet_items) <= 0:
                        continue  # SI AUCUN MATCHS RÉCUPÉRÉS ON PASSE AU SUIVANT
                    for bet_item in bet_items:
                        try:
                            # on récupère le score
                            div_bet_score = bet_item.find_elements(By.CLASS_NAME,
                                                                   'c-events-scoreboard__lines_tennis')
                        except:
                            txtlog = "Impossible de récupérer le score"
                            config.log(txtlog, 'warning', True)
                            print(txtlog)
                            continue
                        else:
                            # si le score est récupéré
                            if len(div_bet_score) <= 0:
                                print("pas de sc")
                                continue
                            # on le vérifie
                            bet_score = GetMatchScore.main(div_bet_score[0],
                                                           config.score_to_start)
                            if bet_score:  # SI LE MATCH EST PRET
                                # ON VERIFIE QU'IL N'A PAS DÉJA ÉTÉ PARIÉ
                                print(' # ON VERIFIE QU IL N A PAS DÉJA ÉTÉ PARIÉ')
                                config.newmatch = VerificationMatchTrouve.main(driver, bet_item,
                                                                               config.matchlist_file_name)
                                print('config.newmatch[0]', config.newmatch[0])
                                if config.newmatch[0]:
                                    if OuverturePageMatch.main(bet_item, config.script_num,
                                                               config.newmatch[1],
                                                               config.running_file_name,
                                                               config.matchlist_file_name):
                                        config.newmatch = config.newmatch[1]
                                        config.match_found = True
                                        break
                                    else:
                                        continue
            else:
                print('pas de get compet')
            if config.match_found:
                AddRunning.main(config.script_num, config.running_file_name)
                break

        if not config.match_found:
            config.log('PAS DE MATCH TROUVE', 'info', True)
            driver.get('https://1xbet.com/fr/live/basketball/')

        # FIN# VERIFICATION SI PAGE DE MATCH LIVE
    # END SCRIPT RECHERCHE DE MATCH
    return config.match_found


def _ajouter_matchs_todo(matches):
    """
    Ajoute à matches_todo (local + distant) des matchItems issus de traiter_matchlist :
    [players, league, match_id, date, proba40A, sofascore_link, script_types].
    """
    for match in matches:
        try:
            players = match[0]
            if isinstance(players, (list, tuple)):
                players_str = " - ".join(str(p).strip().strip("[]'\"") for p in players)
            else:
                players_str = str(players).strip().strip("[]'\"")

            league = match[1]
            match_id = match[2]
            date_str = match[3]
            prob = match[4]
            link = match[5]
            # Même ordre que celui appliqué à l'exécution pour la famille 1530A
            # (_load_dynamic_scripttypes, config.SCRIPTTYPE_ORDER_1530A : 150, 015,
            # 030, 300, 15A, 30A — 015 toujours après 150 et avant 15A) : appliqué
            # dès l'écriture pour que l'ordre stocké dans matches_todo (affiché tel
            # quel au dashboard) soit déjà correct, pas seulement au moment du pari
            # (demandé le 2026-11-06).
            _raw_types = match[6] if len(match) > 6 else []
            _order = config.SCRIPTTYPE_ORDER_1530A
            _sorted_types = sorted(
                _raw_types,
                key=lambda st: _order.index(st) if st in _order else len(_order)
            )
            script_types_json = json.dumps(_sorted_types)
            total_gain = str(match[7]) if len(match) > 7 else '0'
            match_info = "|".join([
                players_str, str(league), str(match_id), str(date_str),
                str(prob), str(link), script_types_json, total_gain
            ])

            success = match_manager.add_match_todo(match_info)
            if success:
                config.log(f"Match ajouté à la liste: {match[0]} vs {match[1]}", 'success', False)
            else:
                config.log(f"Match déjà dans la liste: {match[0]} vs {match[1]}", 'warning', False)
        except Exception as e:
            config.log(f"Erreur lors de l'ajout du match: {str(e)}", 'error', False)


def _classer_match_a_la_volee(p1, p2, ligue_name, match_id):
    """
    Classement à la volée d'un match live absent de matches_todo (ex : match ITF
    décalé, plus listé en pré-match au moment du classement du jour) : calcule ses
    scriptTypes via l'API auxotracker exactement comme le classement (traiter_matchlist)
    et l'ajoute à matches_todo s'il en a. Retourne True si le match a au moins un
    scriptType valide pour ce bot.

    Retentée à CHAQUE passage de la recherche live tant que le match reste sans
    scriptType exploitable (plus de blocage "une seule tentative par process") : les
    stats auxotracker peuvent devenir suffisantes/fiables (ex: sample_games_set1 qui
    grossit) après un premier échec, un match rejeté une fois mérite donc d'être
    réessayé plutôt qu'ignoré pour le reste du process (changement demandé le
    2026-11-09). Rien n'est écrit en base sur un échec (_ajouter_matchs_todo n'est
    appelé qu'en cas de succès), donc rien à invalider ici pour permettre le retry.
    """
    if match_manager.get_match_script_config(match_id):
        return False  # déjà classé (scriptTypes d'une autre famille ou aucun) -- recalculer ne changerait rien
    config.log(f'{match_id} absent du classement : calcul des scriptTypes à la volée', 'info', False, 4, False)
    match_date = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    goodmatch = traiter_matchlist([[[p1, p2], ligue_name, match_id, match_date]])
    if not goodmatch:
        return False
    _ajouter_matchs_todo(goodmatch)
    return bool(_get_valid_scripttypes_for_match(match_id))


def _finaliser_classement(matchlist):
    """
    Traitement commun (Selenium et bridge) après collecte de la matchlist brute :
    sauvegarde JSON, calcul des probabilités, tri/priorisation par ligue, ajout au
    match_manager, sauvegarde de la date de classement, rotation des fichiers matchlist_*.json.
    Extrait de classementeDeMatch pour être partagé entre les deux chemins.
    """
    purged = match_manager.purge_remote_past_matches()
    if purged:
        config.log(f"{purged} match(s) passé(s) supprimé(s) de la liste distante", 'info', False)
    config.log(f"Matchlist brute : {len(matchlist)} matchs", 'info', False)
    sauvegarder_matchlist_json(matchlist)
    goodmatch = traiter_matchlist(matchlist)
    config.log(f"{len(goodmatch)}/{len(matchlist)} matchs avec au moins un scriptType", 'info', False)
    # Tri par proba40A (index 4 du matchItem : [players, league, match_id, date, proba40A,
    # sofascore_link, script_types]) — un index relatif (x[-2]) est fragile ici, il a déjà
    # pointé silencieusement vers le mauvais champ après l'ajout de script_types/link.
    tableau_trie = sorted(goodmatch, key=lambda x: x[4], reverse=True)

    def prioritize_matches_by_league(matches):
        # Plus de plafond (max_matches=30 retiré à la demande de l'utilisateur,
        # 2026-10-17 : la moitié des matchs du jour étaient perdus avant même
        # d'être pariables) — on garde seulement l'ordre de priorité par ligue
        # (ATP > Challenger > WTA > ITF), tous les matchs qualifiés sont inclus.
        priority_groups = {i: [] for i in range(1, 9)}
        for match in matches:
            ligue_name = match[1].lower()
            has_qualification = 'qualification' in ligue_name
            if 'atp' in ligue_name:
                priority = 4 if has_qualification else 1
            elif 'challenger' in ligue_name:
                priority = 5 if has_qualification else 2
            elif any(wta_term in ligue_name for wta_term in ['wta', 'féminin', 'femmes', 'women']):
                priority = 6 if has_qualification else 3
            elif 'itf' in ligue_name or 'world tennis' in ligue_name:
                # 1xBet a renommé la catégorie ITF en "World Tennis" (2026-10-17) —
                # on garde 'itf' pour compat si jamais le libellé change de nouveau.
                priority = 8 if has_qualification else 7
            else:
                priority = 8
            priority_groups[priority].append(match)

        final_matches = []
        for priority in sorted(priority_groups.keys()):
            group_sorted = sorted(priority_groups[priority], key=lambda x: x[4], reverse=True)
            final_matches.extend(group_sorted)
        return final_matches

    top_matches = prioritize_matches_by_league(tableau_trie)
    _ajouter_matchs_todo(top_matches)

    last_classement_file = os.path.join(config.projectPath, "DataFiles", "last_classement.txt")
    try:
        with open(last_classement_file, 'w') as f:
            f.write(datetime.now().strftime("%Y-%m-%d"))
            config.last_classement = datetime.now().strftime("%Y-%m-%d")
            config.log(f"Date du dernier classement sauvegardée: {datetime.now().strftime('%Y-%m-%d')}", 'info', False)
    except Exception as e:
        config.log(f"Erreur lors de la sauvegarde de la date: {str(e)}", 'error', False)

    done_dir = os.path.join(config.projectPath, "DataFiles", "done")
    os.makedirs(done_dir, exist_ok=True)
    datafiles_path = os.path.join(config.projectPath, "DataFiles")
    for filename in os.listdir(datafiles_path):
        if filename.startswith('matchlist_') and filename.endswith('.json'):
            src_path = os.path.join(datafiles_path, filename)
            dst_path = os.path.join(done_dir, filename)
            try:
                os.rename(src_path, dst_path)
            except Exception as e:
                config.log(f"Erreur lors du déplacement de {filename} vers done: {str(e)}", 'warning', False)


def _extract_matches_for_league(ligue_name, href, today, current_year):
    """
    Navigue vers la page d'une ligue et en extrait les matchs (mêmes règles que le
    Selenium d'origine : date/heure valides, pas dans le futur, ≥2 joueurs).
    Factorisée pour être partagée entre _bridge_scan_matchlist (ligues du dashboard,
    classement "simple") et _bridge_scan_matchlist_full (menu complet des
    compétitions, classement "complet").
    """
    from websocket_server import bridge

    matches = []
    config.log(f'Accès à : {href}', 'info', False)
    # Une ligue qui ne répond pas (page lente, timeout du bridge) ne doit pas faire
    # tomber tout le classement : l'exception remontait jusqu'au lanceur et arrêtait
    # le bot. Une nouvelle tentative, puis on passe à la ligue suivante.
    matches_resp = None
    for tentative in (1, 2):
        try:
            bridge.navigate(href)
            matches_resp = bridge.scan_league_matches()
            break
        except Exception as e:
            config.log(f'Ligue {ligue_name} illisible (tentative {tentative}/2) : {e}', 'warning', False)
    if not matches_resp:
        return matches
    for m in matches_resp.get('matches') or []:
        try:
            day_month = (m.get('date') or '').strip()
            time_parts = (m.get('time') or '').strip().split()
            hour = _to_24h_time(time_parts[0], time_parts[1] if len(time_parts) > 1 else None) if time_parts else None
            if not day_month or not hour:
                continue
            match_date_only = datetime.strptime(f"{day_month}/{current_year}", "%d/%m/%Y").date()
            if match_date_only > today:
                continue
            match_date = datetime.strptime(
                f"{day_month}/{current_year} {hour}:00", "%d/%m/%Y %H:%M:%S"
            ).strftime("%Y-%m-%d %H:%M:%S")

            players_name = m.get('players') or []
            if len(players_name) <= 1:
                continue

            newmatch_parts = m['href'].split('-')
            newmatch_id = newmatch_parts[-3] + '-' + newmatch_parts[-2] + '-' + newmatch_parts[-1]

            matches.append([players_name, ligue_name, newmatch_id, match_date])
        except Exception:
            continue
    return matches


def _bridge_scan_matchlist():
    """
    Port bridge de la boucle de scraping Selenium de classementeDeMatch (lignes ~805-955) :
    parcourt les ligues (page desktop 'à venir') puis les matchs de chaque ligue, avec le
    même filtrage (getCompet) et le même parsing de date que le code Selenium d'origine.
    Retourne une matchlist au même format : [[players_name, ligue_name, newmatch_id, match_date], ...]
    """
    from websocket_server import bridge

    bridge.navigate(config.site_line_url)
    leagues_resp = bridge.scan_league_list()
    leagues = leagues_resp.get('leagues') or []
    config.log(f"{len(leagues)} ligues mises en avant sur la page tennis", 'info', False)
    matchlist = []
    today = datetime.now().date()
    current_year = datetime.now().year

    for lg in leagues:
        config.ligue_name = lg.get('name')
        if not config.ligue_name or not getCompet():
            continue
        matchlist.extend(_extract_matches_for_league(config.ligue_name, lg['href'], today, current_year))

    return matchlist


def _bridge_scan_matchlist_full():
    """
    Port bridge de newclassementeDeMatch (classement "complet") : au lieu de se limiter
    aux ligues déjà affichées sur le dashboard /line/tennis (celles avec de l'activité
    récente), parcourt le menu latéral complet des compétitions (regroupées par pays,
    avec des sous-groupes à déplier) pour récupérer la totalité des compétitions du
    moment, pas seulement celles mises en avant. Réutilise ensuite exactement la même
    extraction de matchs par ligue que _bridge_scan_matchlist.
    """
    from websocket_server import bridge

    bridge.navigate(config.site_line_url)
    config.log("Lecture du menu complet des compétitions (peut prendre 1 à 3 min)...", 'info', False)
    try:
        leagues_resp = bridge.scan_full_league_menu()
    except Exception as e:
        # Typiquement un TimeoutError quand l'extension n'a pas été rechargée dans Chrome
        # (service worker sans la commande -> jamais de réponse) : sans ce repli,
        # l'exception remontait jusqu'au lanceur et arrêtait le bot.
        leagues_resp = {'success': False, 'error': str(e)}
    leagues = leagues_resp.get('leagues') or []
    if not leagues_resp.get('success') or not leagues:
        config.log(
            f"Menu complet des compétitions illisible ({leagues_resp.get('error')}) — "
            f"repli sur le classement simple. Recharger l'extension dans chrome://extensions ?",
            'warning', False
        )
        return _bridge_scan_matchlist()
    config.log(f"{len(leagues)} compétitions dans le menu complet", 'info', False)
    matchlist = []
    today = datetime.now().date()
    current_year = datetime.now().year

    for i, lg in enumerate(leagues, 1):
        config.ligue_name = lg.get('name')
        if not config.ligue_name or not getCompet():
            continue
        config.log(f"[{i}/{len(leagues)}] {config.ligue_name}", 'info', False)
        # Les liens du menu latéral pointent sur la version mobile : on force le desktop,
        # comme le Selenium d'origine (seule version dont scan_league_matches lit le DOM).
        href = lg['href'].split('?')[0] + '?platform_type=desktop'
        matchlist.extend(_extract_matches_for_league(config.ligue_name, href, today, current_year))

    return matchlist


def classementeDeMatch(driver, use_json_cache=True):
    from Functions.BridgeAdapter import bridge_active
    if bridge_active():
        config.error = False
        config.match_found = False
        save_site_type = config.site_type
        config.site_type = 'new_site'
        # Le classement lui-même garde tous ses logs affichés (pas d'effacement ligne
        # par ligne, cf. clear=False sur ses appels config.log) — on n'efface le bloc
        # entier qu'une fois le classement terminé, via le nombre de lignes écrites
        # entre-temps (config.log_line_count, incrémenté par chaque config.log()).
        _log_start = config.log_line_count
        try:
            matchlist = charger_matchlist_depuis_json() if use_json_cache else None
            if matchlist is None:
                matchlist = _bridge_scan_matchlist()
            _finaliser_classement(matchlist)
        finally:
            config.site_type = save_site_type
            config.log_clear_line(config.log_line_count - _log_start)
        return
    driver.get(config.site_line_url)
    config.error = False
    config.match_found = False
    save_site_type = config.site_type
    config.site_type = 'new_site'
    while not config.match_found and not config.error:
        line = 0
        config.init_variable()
        matchlist_from_json = None
        if use_json_cache:
            matchlist_from_json = charger_matchlist_depuis_json()

        if matchlist_from_json is not None:
            # Utiliser la matchlist du fichier JSON
            matchlist = matchlist_from_json
            config.log(f"Matchlist chargée depuis JSON - {len(matchlist)} matchs", 'info', True)
        else:
            """On vérifie si c'est la page d'un match """
            config.match_found = GetIfMatchPage(driver)
            # SCRIPT RECHERCHE DE MATCH
            # EST CE QUE LE SCRIPT PEUT DÉMARRER? (NUM SCRIPT PRECEDENT EN COURS)
            # script_manager.check_previous_scripts(config.scriptType, config.script_num)
            # VERIFICATION SI PAGE DE LIST LIVE"""
            if not VerificationListeMatchLive(driver):
                config.error = True
                driver.get(config.site_line_url)
                return False
            # RECUPERATION DES LIGUES EN COURS
            bet_list_ligue = driver.find_elements(By.CLASS_NAME, config.classes['dashboard_champ'][config.site_type])
            matchlist = []
            liguelist = []
            for bet_ligue in bet_list_ligue:
                # ON RÉCUPÈRE LE NOM DE LA LIGUE
                config.ligue_name = GetLigueName.main(bet_ligue)
                # EN CAS D'ERREUR
                if not config.ligue_name:
                    config.error = False
                    break
                liguelist.append([bet_ligue.find_elements(By.CLASS_NAME,
                                                          config.classes['dashboard_champ_name'][config.site_type])[
                    0].get_attribute(
                    "href"), config.ligue_name])

            for link in liguelist:
                if link[0]:
                    config.ligue_name = link[1]
                    if not getCompet():
                        config.log('Compétition non autorisé', 'warning', True)
                        continue
                    config.log(f'Accès à : {link[0]}', 'info', True)
                    driver.get(link[0])
                else:
                    continue

                if not WaitWhileTimeAppear(driver):
                    config.log('Wait time appear', 'warning', True)
                    continue

                bet_list_ligue = driver.find_elements(By.CLASS_NAME,
                                                      config.classes['dashboard_champ_body_games'][config.site_type])
                # POUR CHAQUE LIGUE RÉCUPÉRÉE
                for bet_ligue in bet_list_ligue:

                    # ON VÉRIFIE QUE LA COMPET EST JOUABLE
                    line += 1
                    # ON RÉCUPÈRE LES MATCHS DE LA LIGUE
                    try:
                        bet_items = driver.find_elements(By.CLASS_NAME,
                                                         config.classes['dashboard_game_block_row'][
                                                             config.site_type])
                    except:
                        # s'il y une erreur on passe au suivant
                        continue
                    else:
                        if len(bet_items) <= 0:
                            config.log('AUCUN MATCHS RÉCUPÉ', 'warning', True)
                            continue  # SI AUCUN MATCHS RÉCUPÉRÉS ON PASSE AU SUIVANT
                        i = 0
                        for bet_item in bet_items:
                            # Initialiser les variables de date pour éviter des références non définies
                            day_month = None
                            hour = None
                            current_year = None
                            try:
                                # Attendre jusqu'à 10 secondes que l'élément s'affiche dans bet_item
                                time_element = WebDriverWait(bet_item, 10).until(EC.visibility_of_element_located(
                                    (By.CLASS_NAME, 'dashboard-game-info__date')))
                                
                                time_element = bet_item.find_element(By.CLASS_NAME,
                                                                            config.classes['events_time'][
                                                                                config.site_type])

                                if config.site_type == 'old_site':
                                    start_time_text = bet_item.find_element(By.CLASS_NAME,
                                                                            config.classes['events_time'][
                                                                                config.site_type]).text
                                elif config.site_type == 'new_site':
                                    start_date_text = time_element.find_element(By.CLASS_NAME,
                                                                                'dashboard-game-info__date').text
                                    start_date_text = time_element.find_element(By.CLASS_NAME,
                                                                                'dashboard-game-info__date').text
                                    start_time_text = time_element.find_element(By.CLASS_NAME,
                                                                                'dashboard-game-info__time').text
                                    start_time_text = start_date_text + ' ' + start_time_text
                            except Exception as e:
                                events_time_selector = config.classes['events_time'][config.site_type]
                                config.log(
                                    f'heure de debut non trouvé {events_time_selector} {e} ',
                                    'warning', True)
                            else:
                                try:
                                    parts = start_time_text.split()
                                    if len(parts) >= 2:
                                        day_month = parts[0]  # '09/09'
                                        hour = _to_24h_time(parts[1], parts[2] if len(parts) >= 3 else None)
                                        # Ajouter l'année actuelle
                                        current_year = datetime.now().year
                                        match_date_only = datetime.strptime(f"{day_month}/{current_year}",
                                                                            "%d/%m/%Y").date()

                                        # Date actuelle sans l'heure
                                        today = datetime.now().date()

                                        if match_date_only > today:
                                            config.log('Match date later', 'warning', True)
                                            # Match prévu dans le futur, on passe
                                            continue
                                        else:
                                            config.log(match_date_only, 'info', True)
                                except ValueError:
                                    config.log("Erreur de parsing de la date", 'warning', True)

                            try:
                                teams_name = bet_item.find_element(By.CLASS_NAME,
                                                                   config.classes['team_wrap'][config.site_type])
                                players = teams_name.find_elements(By.CLASS_NAME,
                                                                   config.classes['team_name'][config.site_type])
                                players_name = []
                                match = []
                                if len(players) <= 1:
                                    continue
                                for player in players:
                                    player = player.text.split('(')[0]
                                    player = player.strip()
                                    config.log(player, config.newmatch)
                                    players_name.append(player)
                                match.append(players_name)
                                match.append(config.ligue_name)
                                newmatchtxt = bet_item.find_elements(By.CLASS_NAME,
                                                                     config.classes['match_link'][
                                                                         config.site_type])[
                                    0].get_attribute(
                                    "href")
                                newmatch = newmatchtxt.split(
                                    '-')
                                config.newmatch = newmatch[-3] + '-' + newmatch[-2] + '-' + newmatch[-1]
                                match.append(config.newmatch)
                                # N'ajouter la date que si toutes les composantes sont définies
                                if day_month and current_year and hour:
                                    match_date = datetime.strptime(
                                        f"{day_month}/{current_year} {hour}:00",
                                        "%d/%m/%Y %H:%M:%S"
                                    ).strftime("%Y-%m-%d %H:%M:%S")
                                    match.append(match_date)
                                else:
                                    # Si l'heure ou la date n'est pas disponible, ignorer ce match
                                    continue
                                matchlist.append(match)

                            except Exception as e:
                                continue
                    config.log_clear_line(line)
                    line = 0

        # Traitement commun (sauvegarde JSON, probabilités, tri/priorisation, match_manager,
        # date de classement, rotation des fichiers) — partagé avec le chemin bridge, cf. _finaliser_classement.
        _finaliser_classement(matchlist)
        config.log_clear_line(line)
        break
    config.site_type = save_site_type


# Fonction déplacée dans MatchManager


def newclassementeDeMatch(driver):
    from Functions.BridgeAdapter import bridge_active
    if bridge_active():
        # _bridge_scan_matchlist_full() est l'équivalent bridge de cette fonction
        # (menu complet des compétitions) — jamais câblé jusqu'ici, ce qui faisait
        # planter le bot en mode bridge (driver=None, driver.get(...) juste en dessous).
        config.error = False
        config.match_found = False
        save_site_type = config.site_type
        config.site_type = 'new_site'
        _log_start = config.log_line_count
        try:
            matchlist = _bridge_scan_matchlist_full()
            _finaliser_classement(matchlist)
        finally:
            config.site_type = save_site_type
            config.log_clear_line(config.log_line_count - _log_start)
        return
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    driver.get(config.site_line_url)
    WebDriverWait(driver, 15).until(
        EC.presence_of_element_located((By.CLASS_NAME, 'sports-menu-app-sport'))
    )
    config.error = False
    print('RECHERCHE DE MATCH')
    config.match_found = False
    save_site_type = config.site_type
    config.site_type = 'new_site'
    while not config.match_found and not config.error:
        line = 0
        config.init_variable()
        """On vérifie si c'est la page d'un match """
        config.match_found = GetIfMatchPage(driver)
        # SCRIPT RECHERCHE DE MATCH
        # EST CE QUE LE SCRIPT PEUT DÉMARRER? (NUM SCRIPT PRECEDENT EN COURS)
        script_manager.check_previous_scripts(config.scriptType, config.script_num)
        # VERIFICATION SI PAGE DE LIST LIVE"""
        if not VerificationListeMatchLive(driver):
            config.error = True
            print("PAGE VIDE")
            driver.get(config.site_line_url)
            return False
        # VÉRIFICATION S'IL EXISTE UN FICHIER JSON DE MATCHLIST
        matchlist_from_json = charger_matchlist_depuis_json()

        if matchlist_from_json is not None:
            # Utiliser la matchlist du fichier JSON
            matchlist = matchlist_from_json
            config.log(f"Matchlist chargée depuis JSON - {len(matchlist)} matchs", 'info', True)
        else:
            # Procéder au scraping normal
            config.log("Aucun fichier JSON valide trouvé, procédure de scraping normale", 'info', True)

            # RECUPERATION DES LIGUES EN COURS
            tennis_menu = driver.find_elements(By.CLASS_NAME,
                                               'sports-menu-app-sport')

            country = driver.find_element(By.CLASS_NAME, 'sports-menu-group-by-country')
            # print('find countries')
            countrybutton = country.find_elements(By.CLASS_NAME, 'sports-menu-group-by-champ')
            links = []
            liguelist = []

            for cntrybtn in countrybutton:
                # print('country', cntrybtn.text.lower())
                if ('double' in cntrybtn.text.lower()
                        or 'spéciaux' in cntrybtn.text.lower()
                        or 'special' in cntrybtn.text.lower()
                        or 'mixte' in cntrybtn.text.lower()
                        or 'gagnant' in cntrybtn.text.lower()
                        or 'winner' in cntrybtn.text.lower()
                        or 'utr' in cntrybtn.text.lower()):
                    continue
                classes = cntrybtn.get_attribute("class")  # récupère toutes les classes dans une string
                linkcontent = cntrybtn.find_element(By.CLASS_NAME, 'ui-nav-link__content')
                link = linkcontent.get_attribute(
                    "href")
                ligue_name = linkcontent.get_attribute("title")
                print('ligue_name1', ligue_name)
                # Vérifier si 'nav_link' est absent
                if "sports-menu-app-champ-with-sub-champs-group__item" not in classes.split() and link:
                    print('link', link)
                    links.append(link)
                    liguelist.append([link, ligue_name])
                    continue
                elif linkcontent:
                    linkcontent.click()
                    print('click country', linkcontent.text)
                else:
                    continue

                liguebtn = driver.find_elements(By.CLASS_NAME, 'sports-menu-app-champ-with-sub-champs-group__item')
                for lbtn in liguebtn:
                    # ON RÉCUPÈRE LE NOM DE LA LIGUE (plus robuste : fallback sur .text / aria-label)
                    try:
                        ligue_elem = lbtn.find_element(By.CLASS_NAME, 'ui-nav-link__content')
                        ligue_name = ligue_elem.get_attribute("title") or ligue_elem.text or ligue_elem.get_attribute("aria-label") or ""
                        ligue_name = ligue_name.strip()
                        ligue_name = ligue_name.replace('.', '')  # Nettoyage de caractères indésirables
                        link = ligue_elem.get_attribute("href") or ""
                        print('ligue_name2', ligue_name)
                    except Exception as e:
                        config.log(f"Erreur récupération ligue: {e}", 'warning', True)
                        continue
                    if ('double' in link.lower()
                            or 'spéciaux' in link.lower()
                            or 'mixte' in link.lower()
                            or 'gagnant' in link.lower()
                            or 'winner' in link.lower()
                            or 'utr' in link.lower()
                            or 'double' in link.lower()):
                        continue
                    print('link', link)
                    links.append(link)
                    liguelist.append([link, ligue_name])

                linkcontent.click()
                time.sleep(2)
                print('fermeture')
            matchlist = []
            print('liguelist', liguelist)
            for link in liguelist:
                if link[0]:
                    config.ligue_name = link[1]
                    print('ligue_name', config.ligue_name)
                    if not getCompet():
                        config.log('Compétition non autorisé', 'warning', True)
                        continue
                    if config.site_type == 'new_site':
                        link[0] = link[0].replace('?platform_type=mobile', '')
                        link[0] = f'{link[0]}?platform_type=desktop'
                    config.log(f'Accès à : {link[0]}', 'info', True)
                    driver.get(link[0])
                else:
                    continue

                if not WaitWhileTimeAppear(driver):
                    config.log('Wait time appear', 'warning', True)
                    continue

                bet_list_ligue = driver.find_elements(By.CLASS_NAME,
                                                      config.classes['dashboard_champ_body_games'][config.site_type])
                # POUR CHAQUE LIGUE RÉCUPÉRÉE
                for bet_ligue in bet_list_ligue:

                    # ON VÉRIFIE QUE LA COMPET EST JOUABLE
                    line += 1
                    # ON RÉCUPÈRE LES MATCHS DE LA LIGUE
                    try:
                        bet_items = driver.find_elements(By.CLASS_NAME,
                                                         config.classes['dashboard_game_block_row'][
                                                             config.site_type])
                    except:
                        # s'il y une erreur on passe au suivant
                        continue
                    else:
                        if len(bet_items) <= 0:
                            config.log('AUCUN MATCHS RÉCUPÉ', 'warning', True)
                            continue  # SI AUCUN MATCHS RÉCUPÉRÉS ON PASSE AU SUIVANT
                        i = 0
                        for bet_item in bet_items:
                            # Initialiser les variables de date pour éviter des références non définies
                            day_month = None
                            hour = None
                            current_year = None
                            try:
                                print('try time')
                                # Attendre jusqu'à 10 secondes que l'élément s'affiche dans bet_item
                                time_element = WebDriverWait(bet_item, 10).until(EC.visibility_of_element_located(
                                    (By.CLASS_NAME, 'dashboard-game-info__date')))
                                
                                time_element = bet_item.find_element(By.CLASS_NAME,
                                                                            config.classes['events_time'][
                                                                                config.site_type])

                                if config.site_type == 'old_site':
                                    print('old site time')
                                    start_time_text = bet_item.find_element(By.CLASS_NAME,
                                                                            config.classes['events_time'][
                                                                                config.site_type]).text
                                elif config.site_type == 'new_site':
                                    print('new site time')
                                    start_date_text = time_element.find_element(By.CLASS_NAME,
                                                                                'dashboard-game-info__date').text
                                    start_date_text = time_element.find_element(By.CLASS_NAME,
                                                                                'dashboard-game-info__date').text
                                    start_time_text = time_element.find_element(By.CLASS_NAME,
                                                                                'dashboard-game-info__time').text
                                    start_time_text = start_date_text + ' ' + start_time_text
                            except Exception as e:
                                events_time_selector = config.classes['events_time'][config.site_type]
                                config.log(
                                    f'heure de debut non trouvé {events_time_selector} {e} ',
                                    'warning', True)
                            else:
                                try:
                                    parts = start_time_text.split()
                                    if len(parts) >= 2:
                                        day_month = parts[0]  # '09/09'
                                        hour = _to_24h_time(parts[1], parts[2] if len(parts) >= 3 else None)
                                        # Ajouter l'année actuelle
                                        current_year = datetime.now().year
                                        match_date_only = datetime.strptime(f"{day_month}/{current_year}",
                                                                            "%d/%m/%Y").date()

                                        # Date actuelle sans l'heure
                                        today = datetime.now().date()

                                        if match_date_only > today:
                                            config.log('Match date later', 'warning', True)
                                            # Match prévu dans le futur, on passe
                                            continue
                                        else:
                                            config.log(match_date_only, 'info', True)
                                except ValueError:
                                    config.log("Erreur de parsing de la date", 'warning', True)

                            try:
                                teams_name = bet_item.find_element(By.CLASS_NAME,
                                                                   config.classes['team_wrap'][config.site_type])
                                players = teams_name.find_elements(By.CLASS_NAME,
                                                                   config.classes['team_name'][config.site_type])
                                players_name = []
                                match = []
                                if len(players) <= 1:
                                    continue
                                for player in players:
                                    player = player.text.split('(')[0]
                                    player = player.strip()
                                    config.log(player, config.newmatch)
                                    players_name.append(player)
                                match.append(players_name)
                                match.append(config.ligue_name)
                                newmatchtxt = bet_item.find_elements(By.CLASS_NAME,
                                                                     config.classes['match_link'][
                                                                         config.site_type])[
                                    0].get_attribute(
                                    "href")
                                newmatch = newmatchtxt.split(
                                    '-')
                                config.newmatch = newmatch[-3] + '-' + newmatch[-2] + '-' + newmatch[-1]
                                match.append(config.newmatch)
                                # N'ajouter la date que si toutes les composantes sont définies
                                if day_month and current_year and hour:
                                    match_date = datetime.strptime(
                                        f"{day_month}/{current_year} {hour}:00",
                                        "%d/%m/%Y %H:%M:%S"
                                    ).strftime("%Y-%m-%d %H:%M:%S")
                                    match.append(match_date)
                                else:
                                    # Si l'heure ou la date n'est pas disponible, ignorer ce match
                                    continue
                                matchlist.append(match)

                            except Exception as e:
                                continue
                    config.log_clear_line(line)
                    line = 0

        print(len(matchlist))
        print('matchlist', matchlist)

             # Sauvegarder la matchlist dans un fichier JSON avant traitement
        sauvegarder_matchlist_json(matchlist)

        # Traiter les matchs pour obtenir les probabilités
        goodmatch = traiter_matchlist(matchlist)

        # Tri par proba40A (index 4 du matchItem) — cf. commentaire équivalent dans
        # _finaliser_classement, un index relatif (x[-2]) est fragile ici.
        tableau_trie = sorted(goodmatch, key=lambda x: x[4], reverse=True)

        # Fonction de priorisation des matchs par ligue (plus de plafond — retiré
        # à la demande de l'utilisateur, 2026-10-17 : tous les matchs qualifiés
        # doivent être retenus, pas seulement les N meilleurs)
        def prioritize_matches_by_league(matches):
            """
            Priorise les matchs selon la hiérarchie des ligues :
            1. ATP sans "qualification"
            2. Challenger sans "qualification"
            3. WTA sans "qualification"
            4. ATP avec "qualification"
            5. Challenger avec "qualification"
            6. WTA avec "qualification"
            7. ITF sans "qualification"
            8. ITF avec "qualification"
            """
            # Catégoriser les matchs par priorité
            priority_groups = {
                1: [],  # ATP sans qualification
                2: [],  # Challenger sans qualification
                3: [],  # WTA sans qualification
                4: [],  # ATP avec qualification
                5: [],  # Challenger avec qualification
                6: [],  # WTA avec qualification
                7: [],  # ITF sans qualification
                8: []  # ITF avec qualification
            }

            for match in matches:
                ligue_name = match[1].lower()
                has_qualification = 'qualification' in ligue_name

                # Déterminer la priorité basée sur le nom de la ligue
                if 'atp' in ligue_name:
                    priority = 4 if has_qualification else 1
                elif 'challenger' in ligue_name:
                    priority = 5 if has_qualification else 2
                elif any(wta_term in ligue_name for wta_term in ['wta', 'féminin', 'femmes', 'women']):
                    priority = 6 if has_qualification else 3
                elif 'itf' in ligue_name or 'world tennis' in ligue_name:
                    # 1xBet a renommé la catégorie ITF en "World Tennis" (2026-10-17).
                    priority = 8 if has_qualification else 7
                else:
                    # Autres ligues, priorité basse
                    priority = 8

                priority_groups[priority].append(match)

            # Construire la liste finale en respectant les priorités (toutes les
            # ligues, triées par priorité puis par probabilité décroissante)
            final_matches = []
            for priority in sorted(priority_groups.keys()):
                group = priority_groups[priority]
                group_sorted = sorted(group, key=lambda x: x[4], reverse=True)
                final_matches.extend(group_sorted)

            return final_matches

        # Appliquer la priorisation (ordre uniquement, plus de plafond)
        top_matches = prioritize_matches_by_league(tableau_trie)
        

        for match in top_matches:
            try:
                # Assurer un format propre pour les joueurs: "Joueur A - Joueur B"
                players = match[0]
                if isinstance(players, (list, tuple)):
                    players_str = " - ".join(str(p).strip().strip("[]'\"") for p in players)
                else:
                    # Nettoyer les éventuels crochets/quotes provenant d'une conversion liste->str
                    players_str = str(players).strip().strip("[]'\"")

                # Recomposer la ligne au format attendu
                league = match[1]
                match_id = match[2]
                date_str = match[3]
                prob = match[4]
                link = match[5]
                script_types_json = json.dumps(match[6]) if len(match) > 6 else json.dumps([])
                total_gain = str(match[7]) if len(match) > 7 else '0'
                match_info = "|".join([
                    players_str,
                    str(league),
                    str(match_id),
                    str(date_str),
                    str(prob),
                    str(link),
                    script_types_json,
                    total_gain
                ])

                success = match_manager.add_match_todo(match_info)
                if success:
                    config.log(f"Match ajouté à la liste: {match[0]} vs {match[1]}", 'success', True)
                else:
                    config.log(f"Match déjà dans la liste: {match[0]} vs {match[1]}", 'warning', True)
            except Exception as e:
                config.log(f"Erreur lors de l'ajout du match: {str(e)}", 'error', True)

        # Sauvegarde de la date dans un fichier
        last_classement_file = os.path.join(config.projectPath, "DataFiles", "last_classement.txt")
        try:
            with open(last_classement_file, 'w') as f:
                f.write(datetime.now().strftime("%Y-%m-%d"))
                config.last_classement = datetime.now().strftime("%Y-%m-%d")
                config.log(f"Date du dernier classement sauvegardée: {datetime.now().strftime('%Y-%m-%d')}", 'info',
                           True)
        except Exception as e:
            config.log(f"Erreur lors de la sauvegarde de la date: {str(e)}", 'error', True)
        # Créer le dossier DataFiles/done s'il n'existe pas
        done_dir = os.path.join(config.projectPath, "DataFiles", "done")
        os.makedirs(done_dir, exist_ok=True)

        # Déplacer les anciens fichiers matchlist_*.json dans le dossier done
        datafiles_path = os.path.join(config.projectPath, "DataFiles")
        for filename in os.listdir(datafiles_path):
            if filename.startswith('matchlist_') and filename.endswith('.json'):
                src_path = os.path.join(datafiles_path, filename)
                dst_path = os.path.join(done_dir, filename)
                try:
                    os.rename(src_path, dst_path)
                except Exception as e:
                    config.log(f"Erreur lors du déplacement de {filename} vers done: {str(e)}", 'warning', True)
        config.log_clear_line(line)
        break
    config.site_type = save_site_type

if __name__ == "__main__":
    from ChromeDriver.SetDriver1 import driver
    import sys

    GetIfNewSite(driver)
    # Récupérer le chemin absolu du fichier actuel
    current_file_path = os.path.abspath(__file__)

    # Récupérer le dossier parent du fichier actuel
    parent_directory = os.path.dirname(current_file_path)
    # ajouter un autre niveau parent si nécessaire
    project_directory = os.path.dirname(parent_directory)
    sys.path.append(project_directory)
    rechercheDeMatch(driver)
