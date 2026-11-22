import inspect
import time

from Functions.PlacerMise import PlacerMise
import config
from Functions import GetLigueName, RedisIPC
from Functions.DeleteBet import DeleteBet
from Functions.FisrtGameBet import FirstGameBet
from Functions.GetAndPlaceBet import GetAndPlaceBet
from Functions.GetIfGameStart import GetIfGameEnd, GetIfGameStart
from Functions.GetIfMatchPage import GetIfMatchPage
from Functions.GetIfNewSite import GetIfNewSite
from Functions.GetJeuActuel import GetJeuActuel
from Functions.GetJsonData import DispatchPerte, getGlobalPerte, get1setGlobalPerte
from Functions.GetPlayersName import GetPlayersName
from Functions.GetResult import GetResult
from Functions.GetScoreActuel import GetScoreActuel
from Functions.GetSetActuel import GetSetActuel
from Functions.Managers.MatchManager import match_manager
from Functions.Managers.ScriptManager import script_manager
from Functions.ScriptRechercheDeMatch import rechercheDeMatch
from Functions.ValidationDuParis import ValidationDuParis, QuickValidationDuParis
from Functions.VerificationMatchTrouve import newmatchFromUrl
from Functions.retour_section_tps_reglementaire import RetourTpsReg


def _dernier_numero_point() -> int | None:
    """
    Lit le numéro du dernier point enregistré dans config.all_scores (dict ou
    liste selon le contexte d'appel). Retourne None si aucun score enregistré
    ou en cas d'erreur.
    """
    try:
        if not config.all_scores:
            return None
        if isinstance(config.all_scores, dict):
            vals = list(config.all_scores.values())
            if not vals:
                return None
            last = vals[-1]
        else:
            last = config.all_scores[-1]
        return int(last['numero_point'])
    except Exception:
        return None


def _pari_en_attente() -> bool:
    """
    True si un pari vient d'être placé et n'a pas encore de résultat connu
    (config.validated_bet non vide, 'result' encore None). Utilisée comme
    garde-fou supplémentaire avant toute sortie définitive du match : sans
    ça, la condition de sortie (objectif atteint + plus personne d'autre
    actif + pas de perte globale) peut devenir vraie PENDANT qu'un pari
    réel vient d'être envoyé et attend encore son issue -- le process
    quitte alors le match sans jamais vérifier ce pari, ni GetResult ni
    DeleteBet, l'abandonnant tel quel sur 1xBet (observé en direct le
    2026-11-10 : pari de 5.64€ placé à 03:57:12, sortie complète déclenchée
    5s après à 03:57:17, bien avant qu'un vrai point ne puisse se jouer).
    """
    try:
        return bool(config.validated_bet) and config.validated_bet.get('result') is None
    except Exception:
        return False


def _ok_quitter_malgre_autre_match_actif() -> bool:
    """
    True si on peut considérer "rien d'autre à attendre" pour sortir complètement
    du match courant.

    D'ABORD le garde-fou d'origine, jamais contournable : si un AUTRE scriptType
    est encore actif sur CE match précis (1530A/456P dessus), on ne part jamais --
    peu importe l'éligibilité ailleurs, on ne peut pas abandonner un match qu'on
    partage encore avec un pari actif (bug corrigé le 2026-11-11 : la première
    version de cette fonction ignorait ce cas en excluant le match courant de son
    scan, laissant 15V2 quitter dellelba-alan-wazny alors que 5P/6P y pariaient
    encore activement).

    ENSUITE seulement, la nuance ajoutée le 2026-11-11 : si rien d'autre ne tourne
    sur ce match mais qu'un AUTRE match est actif ailleurs (1530A/456P dessus), on
    ne reste bloqué à l'attendre que si 15V1/15V2 est éligible sur AU MOINS UN de
    ces autres matchs (scriptTypes stockés au classement) -- sinon rester ne sert
    à rien, autant repartir en recherche (qui pourra s'y engager si éligible).
    """
    try:
        if RedisIPC.list_running(exclude_script_type=config.scriptType, matchname=config.newmatch):
            return False
        from Functions.ScriptRechercheDeMatch import _get_valid_scripttypes_for_match
        autres = RedisIPC.get_other_active_matchnames(
            exclude_script_types=['15V1', '15V2'], exclude_matchname=config.newmatch
        )
        if not autres:
            return True
        for match_id in autres:
            if _get_valid_scripttypes_for_match(match_id):
                return False
        return True
    except Exception:
        return False


def _attendre_point_valide_15v(driver):
    """
    Pour 15V1/15V2 : attend que le dernier point enregistré (config.all_scores)
    corresponde au point sur lequel le pari a été validé (numero_point - 1),
    avant de laisser la boucle principale continuer. Factorisée : cette même
    logique était copiée-collée 4 fois à l'identique dans ce fichier
    (cf. AUDIT_MARTINGALE_TENNIS.md §2 sur la duplication de code).
    """
    target = None
    try:
        target = int(config.validated_bet['numero_point']) - 1
    except Exception:
        target = None

    config.log(f'Attente du point {target} pour valider le pari', 'info', indent=3)
    # Garde-fou (demandé le 2026-11-06) : sans ce timeout, une boucle "while not
    # config.error" attendait indéfiniment si config.all_scores arrêtait de
    # progresser (watcher Sofascore/bridge bloqué) -- 15V1/15V2 restaient figés
    # (CPU élevé, aucun log visible car la seule trace était en niveau 'debug',
    # masquée si devMode est désactivé sur ce process). 30s est largement
    # au-dessus du temps normal d'attente d'un point (quelques secondes).
    _wait_start = time.time()
    _TIMEOUT_S = 30
    while not config.error:
        last = _dernier_numero_point()
        config.log(f'Last point: {last}, Target point: {target}', 'debug', indent=4)
        if config.score_actuel == "0:0":
            break
        if last is None or target is None:
            break
        if last >= target:
            break
        if time.time() - _wait_start > _TIMEOUT_S:
            config.log(f'Attente du point {target} abandonnée après {_TIMEOUT_S}s (last={last})', 'warning', False, indent=3)
            break
        GetScoreActuel(driver)
        time.sleep(0.1)


def all_script(driver):
    GetIfNewSite(driver)
    # Nettoyer le script inactif
    script_manager.stop_script(config.scriptType, config.script_num)

    # Initialize dictionary to store all scores
    config.all_scores = {}

    # --------
    # SCRIPT RECHERCHE DE MATCH
    while not rechercheDeMatch(driver) and not config.error:
        config.log('Erreur lors de la recherche de match!', 'error', False, 2)
    # --------
    print('error 0', config.error)
    # Indique qu'un match a été trouvé
    config.match_found = True

    # Si un match est trouvé et qu'il n'y a pas d'erreur
    if config.match_found and not config.error:
        # Démarre le script avec le type et numéro spécifiés
        script_manager.start_script(config.scriptType, config.script_num)

        # Get league name and match URL
        ligue_info = GetLigueName.fromUrl(driver)
        config.ligue_name = ligue_info[0]
        config.match_Url = ligue_info[1]

        # Récupère les noms des joueurs/équipes
        config.teams = GetPlayersName(driver)

        # config.favori_position (classement ATP/WTA) ne sert plus QUE de
        # condition d'activation de 15V1/15V2 sur ce match (go/no-go déjà
        # tranché au classement par compute_script_types_from_match_data,
        # config.scriptTypeList vide si aucun des deux n'est activable) --
        # il ne détermine PLUS quel joueur cibler pour les paris : 15V1 =
        # LE SERVEUR gagne son point, 15V2 = LE RECEVEUR gagne le point,
        # recalculé à CHAQUE pari via l'indicateur balle au service dans
        # GetBetOld.py (le service tourne à chaque jeu, une position fixe
        # favori/non-favori pour tout le match rendait la martingale
        # biaisée — corrigé le 2026-11-06, remplace la logique position
        # fixe du 2026-10-28).
        config.favori_position = None
        if config.scriptType in ('15V1', '15V2'):
            try:
                from Functions.Functions_stats import get_match_link_and_probs
                _match_data = get_match_link_and_probs(config.teams[0], config.teams[1])
                if _match_data:
                    _ranking1 = (_match_data.get('team1') or {}).get('ranking')
                    _ranking2 = (_match_data.get('team2') or {}).get('ranking')
                    if _ranking1 is not None and _ranking2 is not None and float(_ranking1) != float(_ranking2):
                        config.favori_position = 1 if float(_ranking1) < float(_ranking2) else 2
            except Exception as e:
                config.log(f"Impossible de déterminer le favori (classement) pour {config.teams}: {e}", 'warning', True)
            if config.favori_position is None:
                # Classement introuvable (AuxoTracker ne couvre pas ce match, ex:
                # joueurs absents de sa base malgré un sofascore_id individuel --
                # constaté le 2026-11-11 sur Robin Bertrand/Henry Searle) : repli
                # sur team1 par défaut comme favori plutôt que de refuser de parier
                # (demandé le 2026-11-11 -- choix explicite de l'utilisateur parmi
                # plusieurs options proposées : team1 fixe, aléatoire, ou ponctuel).
                config.favori_position = 1
                config.log(f"Favori indéterminé pour {config.teams} — repli sur team1 ({config.teams[0]}) par défaut", 'warning', True)

        # Déterminer l'identifiant du match depuis l'URL
        try:
            newmatchFromUrl(driver)
        except Exception as e:
            config.log(f"Impossible de déterminer newmatch depuis l'URL: {e}", 'warning', False, 1)

        # Récupérer le lien SofaScore stocké localement (table matches_todo.link)
        try:
            print(config.newmatch)
            sofascore_link = match_manager.get_match_link(config.newmatch)
            print(f"lien SofaScore récupéré localement: {sofascore_link}")
            config.sofascore_link = sofascore_link or ''
            if sofascore_link and isinstance(sofascore_link, str) and sofascore_link.startswith('http') and driver is not None:
                config.log(f"Lien SofaScore trouvé localement: {sofascore_link}", 'info', False, 1)
                # Ouvrir le lien dans un nouvel onglet et revenir à l'onglet original
                try:
                    original_handle = driver.current_window_handle
                    new_handle = None
                    try:
                        # Selenium 4 : ouvrir un nouvel onglet de façon fiable
                        driver.switch_to.new_window('tab')
                        driver.get(sofascore_link)
                        new_handle = driver.current_window_handle
                    except Exception:
                        # fallback : utiliser execute_script si new_window n'est pas supporté
                        old_handles = set(driver.window_handles)
                        driver.execute_script("window.open(arguments[0], '_blank');", sofascore_link)
                        time.sleep(0.5)
                        new_handles = set(driver.window_handles)
                        new_tab_handles = list(new_handles - old_handles)
                        if new_tab_handles:
                            new_handle = new_tab_handles[0]
                            try:
                                driver.switch_to.window(new_handle)
                            except Exception:
                                pass

                    if new_handle:
                        # revenir à l'onglet original
                        try:
                            driver.switch_to.window(original_handle)
                        except Exception:
                            pass
                        setattr(config, 'sofascore_tab_handle', new_handle)
                        setattr(config, 'original_tab_handle', original_handle)
                        config.log("Onglet SofaScore ouvert.", 'info', False, 1)
                        from Functions.SofascoreWatcher import start_sofascore_watcher
                        start_sofascore_watcher()
                    else:
                        config.log("Impossible d'ouvrir le nouvel onglet SofaScore.", 'warning', False, 1)
                except Exception as e:
                    config.log(f"Erreur lors de l'ouverture de l'onglet SofaScore: {e}", 'warning', True)
            else:
                # Construire l'URL de l'API auxotracker avec encodage des noms et date du jour
                date_str = time.strftime("%Y-%m-%d")
                p1_enc = config.teams[0].replace(' ', '%20')
                p2_enc = config.teams[1].replace(' ', '%20')
                base_api = "https://api.auxotracker.fr/api/matches/tennis/link"
                api_url = f"{base_api}?team1={p1_enc}&team2={p2_enc}&date={date_str}"
        except Exception as e:
            config.log(f"Erreur lors de la récupération du lien SofaScore: {e}", 'warning', True)

        

        # Vérifie si c'est un nouveau match depuis l'URL
        newmatchFromUrl(driver)
        print('error 4', config.error)
        # Met à jour le statut du match dans le gestionnaire de matchs
        match_manager.add_match(config.newmatch)
        # Le match est engagé : il ne doit plus apparaître comme "à faire" dans
        # matches_todo, sinon il y reste indéfiniment même une fois traité.
        match_manager.remove_match_todo(config.newmatch)
        print('error 5', config.error)
        config.log("-" * 60, "success", False, False, False)
        config.log(f'MATCH OK : {str(config.teams)} | {config.ligue_name}', 'success', False, 0, False)
        config.log("-" * 60, "success", False, False, False)

    if config.error:
        print("❌ Une erreur est survenue, arrêt du script.")
        return False

    for scriptType in config.scriptTypeList:
        config.switchScript(scriptType)
        # matchname manquant ici (contrairement à Functions_431a.py/Functions_456P.py
        # qui le passent déjà) : get_interrupted_match() exclut les lignes avec
        # matchname='' (WHERE matchname != ''), donc un 15V1/15V2 tué puis relancé ne
        # voyait jamais son propre match comme "interrompu à reprendre" -- il repartait
        # sur une recherche normale, retrouvait le match déjà engagé (table matches,
        # "Match déjà parié!") et l'ignorait, abandonnant sa perte en cours (constaté le
        # 2026-11-06 sur Carlos Alcaraz : 15V1/15V2 perdus après redémarrage, 1530A/456P
        # qui passent déjà matchname non affectés).
        RedisIPC.set_running(config.scriptType, True, config.newmatch)
        config.log(f'RECHERCHE INFOS DE MISE {scriptType.upper()}', 'title', False)
        config.ScriptConfig(scriptType).reset()
        config.init_variable()
        if config.perte == 0:
            getGlobalPerte()
        if config.perte == 0:
            get1setGlobalPerte()
        if config.perte == 0:
            # Récupération de perte cross-script via Redis si disponible
            '''if RedisIPC:
                config.perte = RedisIPC.deduct_amount_from_largest()
                RedisIPC.set_loss(config.scriptType, config.perte)'''
            #if RedisIPC.deduct_amount_from_largest(config.mtt_recup):
                #config.wantwin = config.mtt_recup
            config.perte = RedisIPC.deduct_largest(config.newmatch)
        RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
            
        config.log_clear_line()

        # END RECHERCHE INFOS DE MISE
    GetScoreActuel(driver)
    if not config.set_actuel:
        config.error = True
    firstjeu = True
    current_game = int(config.jeu_actuel)
    # Compteur de passages consécutifs où le jeu n'a pas changé (cf. plus bas,
    # branche "jeu inchangé") -- sert à détecter un onglet/connexion bridge
    # figé pour CE process (chaque scriptType a son propre onglet 1xBet,
    # d'autres process peuvent très bien continuer de lire le score à jour sur
    # LEUR propre onglet pendant que celui-ci reste bloqué). Constaté en live
    # le 2026-11-08 sur 15V1 et 15V2 : jeu resté figé ~4min alors que le vrai
    # match avait progressé de 2 jeux (confirmé via match_score, mis à jour
    # par un autre process sur le même match).
    _stale_jeu_count = 0
    _STALE_JEU_FORCE_RELOAD = 90  # ~90 * 2s de sleep ci-dessous ≈ 3 min
    # Même logique que _stale_jeu_count mais pour config.newset (global persistant
    # entre matchs, jamais réinitialisé en arrivant sur un nouveau match) qui peut
    # rester désynchronisé de config.jeu_actuel indéfiniment -- la seule façon de
    # le remettre à jour est justement la condition "newset == jeu_actuel" plus
    # bas, donc s'il part décalé, plus rien ne le recale jamais (même bug que
    # celui corrigé le 2026-11-08 dans Functions_431a.py/Functions_456P.py).
    _stale_passageset_count = 0
    _STALE_PASSAGESET_RESYNC = 15
    allfirstgamebet = False
    while not allfirstgamebet:
        allfirstgamebet = True
        for scriptType in config.scriptTypeList:
            config.switchScript(scriptType)
            # Réaffirme running=1 à chaque passage actif sur ce scriptType -- sans ça,
            # un FIN déclaré une fois (ex: objectif ponctuellement atteint avant que
            # la perte globale ne le bloque, cf. garde-fou get_total_loss plus haut)
            # laissait running=0 alors que le scriptType continuait réellement à
            # parier juste après : deduct_largest() traite un match running=0 comme
            # abandonné et refuse d'y puiser, empêchant 15V1/15V2 de se récupérer
            # mutuellement même avec le seuil de 30€ dépassé (perte réelle observée
            # en direct le 2026-11-09 : 15V2 à 119€ sur machac-borna-gojo, running=0,
            # jamais recouvrée par 15V1 malgré des paris 15V2 toujours actifs).
            RedisIPC.set_running(config.scriptType, True, config.newmatch)
            # Arrêt individuel par scriptType (objectif propre total_want_win[scriptType]) —
            # l'objectif global config.total_gain_wanted n'est plus utilisé (aligné sur 431a).
            all_below_one = all(
                float(config.global_match_win[st]) >= float(config.total_want_win[scriptType]) for st in
                config.scriptTypeList)
            if all_below_one and _ok_quitter_malgre_autre_match_actif() and RedisIPC.get_total_loss(exclude_script_types=['15V1', '15V2'], only_active=True) <= 0 and not _pari_en_attente():
                for st in config.scriptTypeList:
                    config.log(f' {st} : Net profit: {config.global_match_win[st]} / {config.total_want_win[st]}',
                               'success', False)
                    RedisIPC.set_running(st, False)
                return True
            # cf. commentaire détaillé plus bas (bloc "verification du jeu actuel") : même
            # garde-fou get_total_loss ajouté ici pour éviter un faux FIN sur un creux
            # momentané de list_running() (les autres scriptTypes togglent running=0/1
            # entre deux cycles).
            if (float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType])
                    or (RedisIPC.any_other_match_active(exclude_script_types=['15V1', '15V2']) and not _ok_quitter_malgre_autre_match_actif())
                    or RedisIPC.get_total_loss(exclude_script_types=['15V1', '15V2'], only_active=True) > 0
                    or _pari_en_attente()):
                config.log(
                    f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
            else:
                config.log(
                    f' {scriptType} Net profit: {config.global_match_win[scriptType]} /{config.total_want_win[scriptType]}')
                config.log(f" {scriptType} FIN {config.scriptType}", 'success', False)
                RedisIPC.set_running(config.scriptType, False)
                continue

            ##PREPARATTION PREMIER PARIS
            FirstGameBet(driver)
            if not config.validated_bet:
                # Bug corrigé : "allfirstgamebet: False" était une annotation de type
                # (aucun effet), pas une affectation — il manquait le "=". Sans ce fix,
                # la boucle "while not allfirstgamebet" pouvait sortir prématurément
                # alors qu'un pari restait à valider.
                allfirstgamebet = False
    passageset = False
    while not config.error:
        GetJeuActuel(driver)

        # 15V1/15V2 n'ont qu'UN SEUL scriptType dans leur liste -- si FisrtGameBet.py
        # l'a retiré (marché introuvable après 3 tentatives, cf. "retiré de
        # scriptTypeList"), la liste est maintenant vide. Sans ce garde-fou, la boucle
        # "verification du jeu actuel" ci-dessous itère sur une liste vide pour
        # toujours : plus aucun FIN/sortie n'est jamais évalué, le process reste
        # bloqué indéfiniment sur ce match sans rien faire (constaté en live le
        # 2026-11-08). Traiter comme un FIN normal : plus rien à parier ici, repartir
        # sur une recherche de nouveau match.
        if not config.scriptTypeList:
            config.log(f"{config.scriptType}: plus aucun scriptType actif sur ce match (marché introuvable), fin de match", 'warning', False)
            RedisIPC.set_running(config.scriptType, False, config.newmatch)
            return True

        # WAIT FOR GAME START
        if passageset:
            GetSetActuel(driver)
            config.game_start = True
            passageset = False
            # if config.rattrape_perte == 1:
            config.error = False
            txtlog = f"passage set {config.newset}"
            config.newset = int(config.jeu_actuel) + 1
            print(txtlog)
            config.log(txtlog, config.newmatch)
            txtlog = "attente 30 sec"
            print(txtlog)
            config.log(txtlog, config.newmatch)
            for scriptType in config.scriptTypeList:
                config.switchScript(scriptType)
                # Réaffirme running=1 à chaque passage actif sur ce scriptType -- cf.
                # commentaire détaillé sur les autres occurrences de ce même ajout.
                RedisIPC.set_running(config.scriptType, True, config.newmatch)
                # Arrêt individuel par scriptType — objectif global retiré.
                all_below_one = all(
                    float(config.global_match_win[st]) >= float(config.total_want_win[st]) for st in
                    config.scriptTypeList)

                if all_below_one and _ok_quitter_malgre_autre_match_actif() and RedisIPC.get_total_loss(exclude_script_types=['15V1', '15V2'], only_active=True) <= 0 and not _pari_en_attente():
                    for st in config.scriptTypeList:
                        config.log(
                            f' {st} : Net profit: {config.global_match_win[st]} / {config.total_want_win[st]}',
                            'success', False)
                        RedisIPC.set_running(st, False)
                    return True
                if float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType]) or _pari_en_attente():
                    config.log(
                        f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                else:
                    config.log(
                        f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                    config.log(f" {scriptType} FIN {config.scriptType}", 'success', False)
                    RedisIPC.set_running(config.scriptType, False)

                    continue
                config.result = GetResult(driver)
                if config.result == 'WIN':
                    from Functions.MartingaleSequence import finalize_sequence_win
                    finalize_sequence_win(config.scriptType, config.validated_bet.get('montant'), config.validated_bet.get('cote'))
                    #GetIfGameEnd(driver)
                    config.perte = RedisIPC.get_loss(config.scriptType)
                    config.netprofit = round((float(config.validated_bet.get('montant', 0)) * float(config.validated_bet.get('cote', 0))) - float(config.perte), 2)
                    config.global_match_win[scriptType] = float(config.global_match_win[scriptType]) + float(
                        config.netprofit)
                    config.winmatch[scriptType] = config.winmatch[scriptType] + 1
                    RedisIPC.add_gain_to_all(float(config.netprofit), config.newmatch)
                    config.init_variable()

                    if float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType]):
                        print("#RECHERCHE INFOS DE MISE")
                        config.perte = 0
                        if RedisIPC:
                            RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                        config.wantwin =0.2
                        # Récupération de perte cross-script via Redis si disponible
                        # Bug corrigé : "loss" n'était défini nulle part dans ce fichier
                        # (NameError garanti dès cette branche atteinte). config.perte
                        # vient d'être forcé à 0 juste au-dessus, donc la condition
                        # "config.perte == 0" est ici toujours vraie de toute façon —
                        # aligné sur le même bloc de Functions_431a.py qui appelle ces
                        # deux fonctions sans condition supplémentaire.
                        if config.perte == 0:
                            getGlobalPerte()
                        if config.perte == 0:
                            get1setGlobalPerte()
                        if config.perte == 0:
                            # Récupération de perte cross-script via Redis si disponible
                            '''if RedisIPC:
                                config.perte = RedisIPC.deduct_amount_from_largest()
                                RedisIPC.set_loss(config.scriptType, config.perte)'''
                            #if RedisIPC.deduct_amount_from_largest(config.mtt_recup):
                                #config.wantwin = config.mtt_recup
                            config.perte = RedisIPC.deduct_largest(config.newmatch)
                        if RedisIPC:
                            RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                        config.error = False
                        config.log(
                            f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                        config.log(f"Restart {config.scriptType}", 'success', False)

                    else:
                        config.ScriptConfig(scriptType).reset()
                        DeleteBet(driver)

                        # Objectif de ce scriptType atteint : remettre perte à 0 ici aussi,
                        # pas seulement dans la branche "Restart" ci-dessus. Sans ça, si la
                        # sortie anticipée plus bas ne se déclenche pas (un autre process --
                        # 15V1/15V2 -- tourne encore sur ce match), la boucle continue et
                        # replace une mise sur le jeu suivant avec l'ancienne perte jamais
                        # remise à 0, qui ne fait alors que grossir (constaté le 2026-11-06
                        # sur 15V2 : perte 3.075 puis 5.485 après un gain ayant pourtant
                        # atteint l'objectif).
                        config.perte = 0
                        if RedisIPC:
                            RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)

                        config.log(
                            f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                        config.log(f"FIN {config.scriptType}", 'success', False)
                        RedisIPC.set_running(config.scriptType, False)
                        # Tous les scriptTypes ont atteint leur objectif (et aucun autre
                        # process -- 15V1/15V2 -- ne tourne encore sur ce match) : sortir
                        # tout de suite plutôt que d'attendre la fin du jeu en cours pour
                        # repartir sur une recherche de nouveau match (demandé le 2026-11-07).
                        all_below_one = all(
                            float(config.global_match_win[st]) >= float(config.total_want_win[st]) for st in
                            config.scriptTypeList)
                        if all_below_one and _ok_quitter_malgre_autre_match_actif() and RedisIPC.get_total_loss(exclude_script_types=['15V1', '15V2'], only_active=True) <= 0 and not _pari_en_attente():
                            # Envoi consolidé unique pour tout le match ici (pas à chaque
                            # séquence gagnante, cf. MartingaleSequence.py) : ce scriptType a
                            # fini d'intervenir sur ce match à ce point précis (running passe
                            # à False juste au-dessus, plus aucun pari ne sera replacé) --
                            # appeler finalize_match plus tôt (dès "FIN" logué) risquerait un
                            # double comptage si le `continue` plus bas relance un pari (un
                            # sibling 15V1/15V2 encore actif bloque cette sortie), auquel cas
                            # global_match_win continuerait de grossir après un premier envoi.
                            from Functions.MartingaleSequence import finalize_match
                            finalize_match(scriptType, config.global_match_win[scriptType])
                            for st in config.scriptTypeList:
                                config.log(f' {st} Net profit: {config.global_match_win[st]} / {config.total_want_win[st]}',
                                           'success', False)
                                RedisIPC.set_running(st, False)
                            return True
                        continue
                else:
                    firstjeu = True
                    FirstGameBet(driver)
        else:
            if str(config.newset) == str(config.jeu_actuel):  ##SI ON EST SUR LE PROCHAIN SET
                txtlog = " ON EST SUR LE PROCHAIN SET"
                config.newset = int(config.jeu_actuel) + 1
                config.log(txtlog, config.newmatch)
                DeleteBet(driver)
                _stale_passageset_count = 0
                continue
            _stale_passageset_count += 1
            if _stale_passageset_count >= _STALE_PASSAGESET_RESYNC:
                config.log(f"newset ({config.newset}) désynchronisé de jeu_actuel ({config.jeu_actuel}) depuis {_stale_passageset_count} passages -- resynchronisation forcée", 'warning', False)
                config.newset = int(config.jeu_actuel)
                _stale_passageset_count = 0
            if firstjeu or int(current_game) != int(config.jeu_actuel):
                print('firstjeu', firstjeu)
                print('current_game', current_game)
                time.sleep(2)
                firstjeu = False
                current_game = config.jeu_actuel
                _stale_jeu_count = 0
            else:
                # Pas de sleep ici auparavant -- contrairement à la branche "jeu changé"
                # ci-dessus (2s), ce cas (jeu INCHANGÉ, le cas normal en attendant un point
                # pendant un jeu) tournait en boucle serrée : GetJeuActuel en haut de la
                # boucle while revient instantanément avec le même jeu_actuel tant que le
                # point n'a pas progressé, donc rien ne ralentissait les itérations --
                # des dizaines de lignes "verification du jeu actuel" par seconde
                # (constaté le 2026-11-06, 15V2). Alignée sur l'autre branche.
                time.sleep(2)
                _stale_jeu_count += 1
                if _stale_jeu_count >= _STALE_JEU_FORCE_RELOAD:
                    # Onglet/connexion bridge de CE process figé (cf. commentaire plus
                    # haut) -- forcer un vrai rechargement de la page du match pour
                    # tenter de reconnecter/resynchroniser, plutôt que de rester bloqué
                    # indéfiniment sur un jeu périmé.
                    config.log(f"Jeu inchangé depuis {_stale_jeu_count * 2}s, onglet probablement figé -- rechargement forcé", 'warning', False)
                    try:
                        from websocket_server import bridge
                        if bridge.connected and config.match_Url:
                            bridge.navigate(config.match_Url, force=True)
                            time.sleep(3)
                    except Exception as e:
                        config.log(f"Échec du rechargement forcé: {e}", 'warning', False)
                    _stale_jeu_count = 0
                config.log('verification du jeu actuel dans tous les script')
                ok = True
                for scriptType in config.scriptTypeList:
                    config.switchScript(scriptType)
                    # Réaffirme running=1 à chaque passage actif sur ce scriptType -- cf.
                    # commentaire détaillé sur les autres occurrences de ce même ajout.
                    RedisIPC.set_running(config.scriptType, True, config.newmatch)
                    # list_running() seul est sujet à un faux FIN : les autres scriptTypes
                    # (1530A/456P) togglent brièvement leur flag running=0/1 entre deux
                    # cycles de pari -- si ce check tombe pile dans ce creux, il concluait
                    # à tort "plus personne d'actif" et déclenchait FIN, repartant aussitôt
                    # sur un nouveau pari (même perte jamais remise à 0) : boucle de paris
                    # réels toutes les ~2s observée en direct le 2026-11-09 sur
                    # duckworth-cameron-norrie. Ajout du même garde-fou robuste (perte
                    # active réelle, via la table perte/running jointe, pas un flag
                    # instantané) que les autres points de sortie de ce fichier.
                    if (float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType])
                            or (RedisIPC.any_other_match_active(exclude_script_types=['15V1', '15V2']) and not _ok_quitter_malgre_autre_match_actif())
                            or RedisIPC.get_total_loss(exclude_script_types=['15V1', '15V2'], only_active=True) > 0
                            or _pari_en_attente()):
                        config.log(f'Net profit: {config.global_match_win[scriptType]}')
                    else:
                        # Sortie réelle (return True), pas juste un log + continue :
                        # sans ça, tant que config.jeu_actuel ne bouge pas, cette
                        # branche (jeu inchangé) retombe ici en boucle toutes les
                        # ~2s, loguant FIN indéfiniment sans jamais repartir en
                        # recherche d'un nouveau match -- observé en direct le
                        # 2026-11-11 sur ayeni-alex-bolt (FIN répété à 09:55:42,
                        # 46, 48... perte 69.74€ jamais nettoyée côté AuxoTracker).
                        config.log(f'Net profit: {config.global_match_win[scriptType]}', 'success', False)
                        config.log(f"FIN {config.scriptType}", 'success', False)
                        # Remet la perte à 0 avant de sortir -- sinon DispatchPerte
                        # (appelé par le lanceur juste après ce return True) renvoie
                        # cette perte à l'API legacy comme encore à rattraper, alors
                        # que l'objectif vient justement d'être atteint.
                        config.perte = 0
                        RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                        from Functions.MartingaleSequence import finalize_match
                        finalize_match(config.scriptType, config.global_match_win[scriptType])
                        RedisIPC.set_running(config.scriptType, False)
                        return True
        # JEU FINI ON PREPARE LE IPROCHAIN BET

        passageset = False
        current_game = int(config.jeu_actuel)
        for scriptType in config.scriptTypeList:
            config.switchScript(scriptType)
            # Réaffirme running=1 à chaque passage actif sur ce scriptType -- sans ça,
            # un FIN déclaré une fois (ex: objectif ponctuellement atteint avant que
            # la perte globale ne le bloque, cf. garde-fou get_total_loss plus haut)
            # laissait running=0 alors que le scriptType continuait réellement à
            # parier juste après : deduct_largest() traite un match running=0 comme
            # abandonné et refuse d'y puiser, empêchant 15V1/15V2 de se récupérer
            # mutuellement même avec le seuil de 30€ dépassé (perte réelle observée
            # en direct le 2026-11-09 : 15V2 à 119€ sur machac-borna-gojo, running=0,
            # jamais recouvrée par 15V1 malgré des paris 15V2 toujours actifs).
            RedisIPC.set_running(config.scriptType, True, config.newmatch)
            # Check if all script types have global_match_win > 1
            all_below_one = all(
                float(config.global_match_win[st]) >= float(config.total_want_win[st]) for st in
                config.scriptTypeList)
            if all_below_one and _ok_quitter_malgre_autre_match_actif() and RedisIPC.get_total_loss(exclude_script_types=['15V1', '15V2'], only_active=True) <= 0 and not _pari_en_attente():
                for st in config.scriptTypeList:
                    config.log(f' {st} Net profit: {config.global_match_win[st]} / {config.total_want_win[st]}',
                               'success', False)
                return True
            if (float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType])
                    or (RedisIPC.any_other_match_active(exclude_script_types=['15V1', '15V2']) and not _ok_quitter_malgre_autre_match_actif())
                    or RedisIPC.get_total_loss(exclude_script_types=['15V1', '15V2'], only_active=True) > 0
                    or _pari_en_attente()):
                config.log(
                    f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
            else:
                config.log(
                    f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                config.log(f"FIN {config.scriptType}", 'success', False)
                continue
            if config.jeu_actuel == 13:
                config.log('Tie break en cours attente début')
                while config.score_actuel != "0:1" and config.score_actuel != "1:0" and config.score_actuel != "1:1" and config.score_actuel != "2:0" and config.score_actuel != "0:2":
                    GetScoreActuel(driver)
                    if not GetIfMatchPage(driver):
                        config.error = True
                        break
                config.log('tie break commencé... attente fin')
                GetIfGameEnd(driver)
                passageset = False
                break
            else:
                if config.scriptType in ['15V1', '15V2']:
                    _attendre_point_valide_15v(driver)

                GetAndPlaceBet(driver)
                print('GetAndPlaceBet')
                print(config.global_match_win)
                if config.error:
                    # Même correctif que Functions_431a.py (2026-11-20) : GetAndPlaceBet
                    # a échoué à trouver/placer le marché (#ERR345 après plusieurs
                    # tentatives) et a mis config.error -- sans ce retour immédiat, le
                    # code continuait vers GetResult juste en dessous, qui validait un
                    # pari jamais réellement confirmé. Constaté en direct sur
                    # kozlov-clement-chidekh : 15V2 avait déjà atteint son objectif
                    # (+141.24€), puis ce chemin a quand même enchaîné sur un pari
                    # supplémentaire qui a fait basculer le résultat du match à -133.71€.
                    continue
            if config.result == 'RUN':
                print('RUN')
                continue
            GetScoreActuel(driver)
            if not config.validated_bet or config.validated_bet.get('result') is None:
                print('result', config.validated_bet.get('result'))
                GetResult(driver)

            total_gain = RedisIPC.get_total_gain(config.newmatch)-RedisIPC.get_total_loss(config.newmatch)
            config.log(f"Gain total match {config.newmatch}: {total_gain}", 'success', False)
            # Arrêt individuel par scriptType — l'arrêt global sur total_gain_wanted
            # (qui stoppait tout le match dès qu'un seul autre scriptType avait fini
            # de gagner, sans équivalent individuel) a été retiré, aligné sur 431a.

            if config.validated_bet.get('result') == 'LOSE':
                # VÉRIFCATION DU SET ACTUEL
                GetScoreActuel(driver)
                if not config.set_actuel:
                    config.error = True
                if str(int(config.looking_game)) == str(config.jeu_actuel) and config.score_actuel != "0:0":  ## si on est toujours sur le meme set
                    config.log('on est toujours sur le meme jeu', config.newmatch)
                    ##VALIDATION DU PARIS SI SCORE OK
                    validate_bet = False
                    tentative = 0
                    attempts = 3
                    if config.scriptType in ['15V1', '15V2']:
                        attempts = 2
                        while not validate_bet and not config.error and tentative < attempts:
                            tentative = tentative + 1                                     # incrémenter le compteur de tentatives
                            if ValidationDuParis(driver, True):                           # essayer de valider le pari sur le site
                                validate_bet = True                                       # pari validé, on sortira de la boucle while
                                if config.scriptType in ['15V1', '15V2']:
                                    _attendre_point_valide_15v(driver)
                        else:
                            if config.scriptType in ['15V1', '15V2']:
                                continue
                            config.log('validation du paris impossible, tentative firstgamebet ' + str(tentative), config.newmatch)
                            FirstGameBet(driver)
                            validate_bet = True
                            firstjeu = True
                            current_game = int(config.jeu_actuel)
                else:
                    config.log('on est pas sur le meme jeu', config.newmatch)
                    # Vérifier que le point parié existe dans l'historique du jeu
                    FirstGameBet(driver)
                    firstjeu = True
            
            elif config.validated_bet.get('result') == 'WIN':
                from Functions.MartingaleSequence import finalize_sequence_win
                finalize_sequence_win(config.scriptType, config.validated_bet.get('montant'), config.validated_bet.get('cote'))
                config.perte = RedisIPC.get_loss(config.scriptType)
                config.netprofit = round((float(config.validated_bet.get('montant', 0)) * float(config.validated_bet.get('cote', 0))) - float(config.perte), 2)
                config.global_match_win[scriptType] = float(config.global_match_win[scriptType]) + float(
                    config.netprofit)
                config.log(f"netprofit : {config.netprofit}")
                config.winmatch[scriptType] = config.winmatch[scriptType] + 1

                # Tous les scriptTypes ont atteint leur objectif (et aucun autre process --
                # 15V1/15V2 -- ne tourne encore sur ce match) : sortir tout de suite plutôt
                # que d'attendre la fin du jeu en cours (GetIfGameEnd plus bas) pour repartir
                # sur une recherche de nouveau match (demandé le 2026-11-07).
                all_below_one = all(
                    float(config.global_match_win[st]) >= float(config.total_want_win[st]) for st in
                    config.scriptTypeList)
                if all_below_one and _ok_quitter_malgre_autre_match_actif() and RedisIPC.get_total_loss(exclude_script_types=['15V1', '15V2'], only_active=True) <= 0 and not _pari_en_attente():
                    # Objectif atteint : remettre perte à 0 ici (contrairement au Site A,
                    # ce chemin ne le faisait jamais avant finalize_match/return True) --
                    # sans ça, DispatchPerte (appelé juste après par le lanceur une fois
                    # all_script() revenu) renvoyait cette perte déjà comptée dans
                    # netprofit vers l'API legacy, comme une perte encore à rattraper
                    # (constaté le 2026-11-07 : "33.55864 insert in strategy15V2" alors
                    # que ce montant venait tout juste d'être gagné).
                    config.perte = 0
                    if RedisIPC:
                        RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                    # Envoi consolidé unique pour tout le match ici (pas à chaque séquence
                    # gagnante, cf. MartingaleSequence.py) : à ce point précis, ce
                    # scriptType a fini d'intervenir sur ce match (running passe à False
                    # juste après, plus aucun pari ne sera placé) -- appeler finalize_match
                    # plus tôt (dès all_below_one, avant ce check list_running) risquerait
                    # un double comptage si le process continue à parier en attendant un
                    # sibling (branche ci-dessous, global_match_win continuerait de
                    # grossir après un premier envoi déjà fait).
                    from Functions.MartingaleSequence import finalize_match
                    finalize_match(config.scriptType, config.global_match_win[scriptType])
                    for st in config.scriptTypeList:
                        config.log(f' {st} Net profit: {config.global_match_win[st]} / {config.total_want_win[st]}',
                                   'success', False)
                        RedisIPC.set_running(st, False)
                    return True

                mtt_recup = getattr(config, 'mtt_recup', 0.0)
                print("#RECHERCHE INFOS DE MISE")

                RedisIPC.add_gain_to_all(float(config.netprofit), config.newmatch)
                config.perte = 0
                config.wantwin =0.2
                if RedisIPC:
                    RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                total_gain = RedisIPC.get_total_gain(config.newmatch) - RedisIPC.get_total_loss(config.newmatch)
                config.log(f"Gain total match {config.newmatch}: {total_gain} (net gain ajouté: {config.netprofit})", 'success', False)
                if RedisIPC.get_total_loss(config.newmatch) < 20:
                    GetIfGameEnd(driver)
                config.netprofit = 0
                config.validated_bet = {}

                if (float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType])
                        or (RedisIPC.any_other_match_active(exclude_script_types=['15V1', '15V2']) and not _ok_quitter_malgre_autre_match_actif())
                        or RedisIPC.get_total_loss(exclude_script_types=['15V1', '15V2'], only_active=True) > 0):

                    #GetIfGameEnd(driver)

                    #
                    # ---------------------------------------------------------------------------
                    # Récupération de perte cross-script via Redis (priorité sur l'API)
                    # Déduit mtt_recup de la perte Redis la plus élevée tous scripts confondus.
                    # Si Redis est indisponible ou qu'il n'y a rien à déduire
                    # ---------------------------------------------------------------------------
                    if config.perte == 0:
                        # Récupération de perte cross-script via Redis si disponible
                        '''if RedisIPC:
                            config.perte = RedisIPC.deduct_amount_from_largest()
                            RedisIPC.set_loss(config.scriptType, config.perte)'''
                        #if RedisIPC.deduct_amount_from_largest(config.mtt_recup):
                            #config.perte = config.mtt_recup
                        config.perte = RedisIPC.deduct_largest(config.newmatch)
                        
                    # ---------------------------------------------------------------------------
                    #
                    '''if config.perte == 0:
                        getGlobalPerte()
                    if config.perte == 0:
                        get1setGlobalPerte()'''
                    '''if config.perte > 0:
                        GetIfGameEnd(driver)'''
                    if RedisIPC:
                        RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                    config.error = False
                    config.log(
                        f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                    #config.log(f"Restart {config.scriptType}", 'success', False)
                    # VÉRIFCATION DU SET ACTUEL
                    if not config.set_actuel:
                        config.error = True
                    if str(int(config.looking_game)) == str(config.jeu_actuel) and config.score_actuel != "0:0":  ## si on est toujours sur le meme set
                        #config.ScriptConfig(scriptType).reset()
                        #config.log('on est toujours sur le meme set', config.newmatch)
                        ##VALIDATION DU PARIS SI SCORE OK
                        validate_bet = False
                        tentative = 0
                        attempts = 3
                        if config.scriptType in ['15V1', '15V2']:
                            attempts = 1
                        while not validate_bet and not config.error and tentative < attempts:
                            # VÉRIFICATION DU SCORE ACTUEL
                            tentative = tentative + 1
                            PlacerMise(driver)
                            if ValidationDuParis(driver, True):
                                validate_bet = True
                                if config.scriptType in ['15V1', '15V2']:
                                    _attendre_point_valide_15v(driver)
                            else:
                                if config.scriptType in ['15V1', '15V2']:
                                    continue
                                config.log('after win validation du paris impossible, tentative firstgamebet ' + str(tentative), config.newmatch)
                                FirstGameBet(driver)
                                validate_bet = True
                                # firstjeu = True
                                current_game = int(config.jeu_actuel)
                    else:
                        config.ScriptConfig(scriptType).reset()
                        config.log('on est pas sur le meme jeu', config.newmatch)
                        FirstGameBet(driver)
                        # firstjeu = True
                    current_game = int(config.jeu_actuel)
                else:
                    # Même sortie complète que le check équivalent avant l'attente
                    # GetIfGameEnd plus haut (sinon ce check -- qui ne fait que logger
                    # FIN sans jamais return True -- laissait la boucle reprendre un
                    # nouveau jeu alors que l'objectif était atteint et plus personne
                    # d'autre actif : les autres scriptTypes avaient déjà quitté ce
                    # match PENDANT l'attente bloquante de fin de jeu, mais ce
                    # process-ci repartait quand même au lieu de partir en même temps
                    # (observé en direct le 2026-11-10).
                    config.log(
                        f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}',
                        'success', False)
                    config.log(f"FIN {config.scriptType}", 'success', False)
                    from Functions.MartingaleSequence import finalize_match
                    finalize_match(config.scriptType, config.global_match_win[scriptType])
                    RedisIPC.set_running(config.scriptType, False)
                    return True
            else :
                # VÉRIFCATION DU SET ACTUEL
                GetScoreActuel(driver)
                if not config.set_actuel:
                    config.error = True
                if str(int(config.looking_game)) == str(config.jeu_actuel) and config.score_actuel != "0:0":  ## si on est toujours sur le meme set
                    config.log('on est toujours sur le meme jeu', config.newmatch)
                    ##VALIDATION DU PARIS SI SCORE OK
                    validate_bet = False
                    tentative = 0
                    attempts = 3
                    if config.scriptType in ['15V1', '15V2']:
                        attempts = 2
                        while not validate_bet and not config.error and tentative < attempts:
                            tentative = tentative + 1                                     # incrémenter le compteur de tentatives
                            if ValidationDuParis(driver, True):                           # essayer de valider le pari sur le site
                                validate_bet = True                                       # pari validé, on sortira de la boucle while
                                if config.scriptType in ['15V1', '15V2']:
                                    _attendre_point_valide_15v(driver)
                        else:
                            if config.scriptType in ['15V1', '15V2']:
                                continue
                            config.log('validation du paris impossible, tentative firstgamebet ' + str(tentative), config.newmatch)
                            FirstGameBet(driver)
                            validate_bet = True
                            firstjeu = True
                            current_game = int(config.jeu_actuel)
                else:
                    config.log('on est pas sur le meme jeu', config.newmatch)
                    # Vérifier que le point parié existe dans l'historique du jeu
                    FirstGameBet(driver)
                    firstjeu = True
            
        if not GetIfMatchPage(driver):
            config.error = True
            break
    config.switchScript('4315A')
    print("update : " + config.newmatch)
    for i in config.scriptTypeList:
        config.switchScript(i)
        RedisIPC.set_running(config.scriptType, False)
        print('perte', config.perte)
        # Séquence martingale abandonnée en cours (abort opérationnel, pas un gain) --
        # envoyer le pari consolidé "perdu" avant la remise à zéro ci-dessous.
        if config.error and RedisIPC.get_loss(i) > 0:
            from Functions.MartingaleSequence import finalize_sequence_lost
            finalize_sequence_lost(i)
        #DispatchPerte()
        config.ScriptConfig(i).reset()
        config.init_variable()
        config.global_match_win[i] = 0.0  # Initialize win counter for script type (float)
        config.winmatch[i] = 0  # Initialize match counter for script type
        if hasattr(config, 'sofascore_tab_handle'):
            from Functions.SofascoreWatcher import stop_sofascore_watcher
            stop_sofascore_watcher()
            driver.switch_to.window(config.sofascore_tab_handle)
            driver.close()
            delattr(config, 'sofascore_tab_handle')
            driver.switch_to.window(config.original_tab_handle)
    config.all_scores = {}
    # Supprimer le match de la base de données
    match_manager.remove_match(config.newmatch)

    # Nettoyer le script en cours
    script_manager.stop_script(config.scriptType, config.script_num)

    DeleteBet(driver)
    return True
