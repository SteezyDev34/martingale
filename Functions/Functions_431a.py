import inspect
import time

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
from Functions.ValidationDuParis import ValidationDuParis
from Functions.VerificationMatchTrouve import newmatchFromUrl
from Functions.retour_section_tps_reglementaire import RetourTpsReg


_SCORES_DEBUT_TIE_BREAK = ("0:1", "1:0", "1:1", "2:0", "0:2")


def _attendre_debut_tie_break(driver):
    """
    Attend que le tie-break (jeu 12 ou 13) ait effectivement commencé (score sorti
    de "0:0") avant de considérer qu'on peut attendre sa fin. Factorisée pour éviter
    la duplication qui existait entre le traitement direct du jeu 13 et celui du
    jeu 12 (qui enchaîne ensuite sur un jeu 13) — cf. AUDIT_MARTINGALE_TENNIS.md §3.
    """
    config.log('Tie break en cours attente début')
    while config.score_actuel not in _SCORES_DEBUT_TIE_BREAK:
        GetScoreActuel(driver)
        if not GetIfMatchPage(driver):
            config.error = True
            break
    config.log('tie break commencé... attente fin')
    GetIfGameEnd(driver)


def _record_match_history():
    """
    Sauvegarde le gain final de chaque scriptType du match (onglet Historique du
    dashboard) — à appeler avant chaque sortie de fin de match, puisque
    config.global_match_win est remis à zéro juste après.
    """
    snapshot = {st: config.global_match_win.get(st, 0.0) for st in config.scriptTypeList}
    match_manager.record_match_history(config.newmatch, snapshot)


def all_script(driver):
    GetIfNewSite(driver)
    # Nettoyer le script inactif -- config.bot_family (stable, fixé une fois par le
    # lanceur), PAS config.scriptType : celui-ci est muté en cours de match (chaque
    # config.switchScript(i) pendant le pari sur un scriptType précis) et reste collé
    # au dernier marché traité du match qui vient de finir -- stop_script/start_script/
    # check_previous_scripts doivent cibler la clé de famille STABLE ("1530A"), pas ce
    # scriptType transitoire, sinon la ligne running_scripts de la famille n'est jamais
    # nettoyée (reste enregistrée indéfiniment sous le même script_type figé au premier
    # match) et -2 attend un script_type au hasard qu'1 n'a peut-être jamais enregistré
    # -- constaté le 2026-11-19 : 1530A-2 restait bloqué sur "en attente des scripts
    # précédents" malgré 1530A-1 bien actif.
    script_manager.stop_script(config.bot_family, config.script_num)

    # Initialize dictionary to store all scores
    config.all_scores = {}

    # --------
    # SCRIPT RECHERCHE DE MATCH
    # Boucle englobante : si l'engagement du match trouvé est refusé (cf. add_match
    # ci-dessous, un autre process de la même famille l'a engagé entre-temps), on
    # abandonne et on relance la recherche directement ici, sans repasser par le
    # lanceur (qui ferait tourner le nettoyage de fin de match sur scriptTypeList --
    # celui d'un éventuel match PRÉCÉDENT, pas pertinent pour un match jamais engagé).
    while True:
        while not rechercheDeMatch(driver) and not config.error:
            config.log('Erreur lors de la recherche de match!', 'error', False, 2)
        print('error 0', config.error)
        # Indique qu'un match a été trouvé
        config.match_found = True

        if not (config.match_found and not config.error):
            break

        # Démarre le script avec le type et numéro spécifiés (clé de famille stable,
        # cf. commentaire sur stop_script ci-dessus)
        script_manager.start_script(config.bot_family, config.script_num)

        # Get league name and match URL
        ligue_info = GetLigueName.fromUrl(driver)
        config.ligue_name = ligue_info[0]
        config.match_Url = ligue_info[1]

        # Récupère les noms des joueurs/équipes
        config.teams = GetPlayersName(driver)

        # Vérifie si c'est un nouveau match depuis l'URL
        newmatchFromUrl(driver)
        print('error 4', config.error)
        # Met à jour le statut du match dans le gestionnaire de matchs -- add_match
        # renvoie False si une AUTRE instance de la même famille (ex: 1530A-1 vs -2)
        # a déjà engagé ce match_id entre le moment où la recherche l'a jugé libre et
        # cet INSERT : fenêtre de course de plusieurs secondes (navigation + lectures
        # DOM) pendant laquelle rien n'empêchait les deux process de tomber sur le même
        # match tout neuf (constaté le 2026-11-19). Abandonner plutôt que de parier en
        # double sur un match déjà pris par l'autre instance.
        # MAIS : lors d'une REPRISE de notre propre match interrompu (cf. rechercheDeMatch/
        # config.resume_match), la ligne existe déjà en base -- c'est NOUS qui l'avons
        # créée avant le crash/redémarrage, pas une autre instance. add_match() échoue
        # alors systématiquement (même ligne déjà présente) sans que ce soit un conflit :
        # ignorer son retour dans ce cas précis (comportement historique), sinon chaque
        # reprise déclenche un abandon immédiat -> nouvelle recherche -> re-détection de
        # la reprise -> boucle infinie (constaté le 2026-11-19 sur sumizawa-manuel-plunger).
        if not match_manager.add_match(config.newmatch, config.match_Url) and not getattr(config, 'resume_match', False):
            config.log(f'{config.newmatch} déjà engagé par un autre process entre-temps, nouvelle recherche', 'warning', False)
            config.match_found = False
            continue
        # Le match est engagé : il ne doit plus apparaître comme "à faire" dans
        # matches_todo, sinon il y reste indéfiniment même une fois traité.
        match_manager.remove_match_todo(config.newmatch)
        print('error 5', config.error)
        config.log("-" * 60, "success", False, False, False)
        config.log(f'MATCH OK : {str(config.teams)} | {config.ligue_name}', 'success', False, 0, False)
        config.log("-" * 60, "success", False, False, False)
        break

    if config.error:
        print("❌ Une erreur est survenue, arrêt du script.")
        return False

    # Reprise d'un match interrompu (cf. rechercheDeMatch) : on garde la perte en cours
    # de chaque scriptType au lieu d'en reprendre une sur le pot global.
    resuming = getattr(config, 'resume_match', False)
    config.resume_match = False
    for scriptType in config.scriptTypeList:
        RedisIPC.set_running(scriptType, True, config.newmatch)
        config.switchScript(scriptType)
        config.log(f'RECHERCHE INFOS DE MISE {scriptType.upper()}', 'title', False)
        config.ScriptConfig(scriptType).reset()
        config.init_variable()
        if resuming:
            config.perte = RedisIPC.get_loss(scriptType)
            config.log(f'Reprise : perte en cours {scriptType} conservée ({config.perte})', 'info', False)
        if config.perte == 0:
            get1setGlobalPerte()
        if config.perte == 0:
            getGlobalPerte()
        if config.perte == 0:
            config.perte = RedisIPC.deduct_largest(config.newmatch)
        RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
        config.log_clear_line()

        # END RECHERCHE INFOS DE MISE
    GetScoreActuel(driver)
    if not config.set_actuel:
        config.error = True
    GetJeuActuel(driver)
    if not config.jeu_actuel:
        config.jeu_actuel = 1
    firstjeu = True
    current_game = int(config.jeu_actuel)
    allfirstgamebet = False
    while not allfirstgamebet:
        allfirstgamebet = True
        for scriptType in config.scriptTypeList:
            config.switchScript(scriptType)
            # Arrêt individuel par scriptType (objectif propre total_want_win[scriptType]) —
            # l'objectif global config.total_gain_wanted n'est plus utilisé ici.
            all_below_one = all(
                float(config.global_match_win[st]) >= float(config.total_want_win[scriptType]) for st in
                config.scriptTypeList)
            if all_below_one:
                for st in config.scriptTypeList:
                    config.log(f' {st} : Net profit: {config.global_match_win[st]} / {config.total_want_win[st]}',
                               'success', False)
                _record_match_history()
                return True
            if float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType]):
                config.log(
                    f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
            else:
                config.log(
                    f' {scriptType} Net profit: {config.global_match_win[scriptType]} /{config.total_want_win[scriptType]}')
                config.log(f" {scriptType} FIN 3 {config.scriptType}", 'success', False)
                RedisIPC.set_running(config.scriptType, False, config.newmatch)
                continue

            # Pari déjà placé pour ce scriptType lors d'un tour précédent de cette boucle
            # (relancée parce qu'un AUTRE scriptType n'avait pas pu parier) : ne pas
            # re-parier, sinon double mise sur le même jeu et le premier pari n'est plus
            # suivi — gagné mais jamais compté (incident 15A du 2026-10-02).
            if config.validated_bet:
                continue
            ##PREPARATTION PREMIER PARIS
            FirstGameBet(driver)
            if not config.validated_bet:
                allfirstgamebet = False

    # RETOUR SUR LA SECTION TPS REGLEMENTAIRE
    print(f'{config.PURPLE}-' * 30)
    print(f'{config.PURPLE}FIRST GAME DONE')
    print(f'{config.PURPLE}-' * 30)
    waitendgame = True
    firstjeu = True
    for scriptType in config.scriptTypeList:
        config.switchScript(scriptType)
        if (config.validated_bet and int(config.jeu_actuel) == int(config.validated_bet.get('jeu')) and int(
                config.set_actuel) == int(
            config.validated_bet.get('set'))) or config.scriptType == '15V1' or config.scriptType == '15V2':
            waitendgame = False
            break

    if waitendgame:
        GetIfGameEnd(driver)
    RetourTpsReg(driver)
    passageset = False
    # Détecte le cas où config.newset (global persistant entre matchs, jamais
    # réinitialisé en arrivant sur un nouveau match/set) reste désynchronisé de
    # config.set_actuel indéfiniment -- la seule façon de le remettre à jour est
    # justement la condition "newset == set_actuel" ci-dessous, donc s'il part
    # décalé, plus rien ne le recale jamais et la transition de set (Site A,
    # bet placing + checks FIN inclus) n'est plus jamais traitée (même bug que
    # celui corrigé le 2026-11-08 dans Functions_456P.py). Resynchronise de
    # force après quelques passages sans transition détectée.
    _stale_passageset_count = 0
    _STALE_PASSAGESET_RESYNC = 15
    RedisIPC.set_running(config.scriptType, True, config.newmatch)
    while not config.error:
        GetJeuActuel(driver)

        # WAIT FOR GAME START
        if passageset:
            GetSetActuel(driver)
            config.game_start = True
            passageset = False
            # if config.rattrape_perte == 1:
            config.error = False
            txtlog = f"passage set {config.newset}"
            config.newset = int(config.set_actuel) + 1
            print(txtlog)
            config.log(txtlog, config.newmatch)
            txtlog = "attente 30 sec"
            print(txtlog)
            config.log(txtlog, config.newmatch)
            for scriptType in config.scriptTypeList:
                config.switchScript(scriptType)
                # Arrêt individuel par scriptType — objectif global retiré.
                all_below_one = all(
                    float(config.global_match_win[st]) >= float(config.total_want_win[st]) for st in
                    config.scriptTypeList)
                total_gain = RedisIPC.get_total_gain(config.newmatch)-RedisIPC.get_total_loss(config.newmatch)
                if all_below_one:
                    for st in config.scriptTypeList:
                        config.switchScript(st)
                        config.log(
                            f' {st} : Net profit: {config.global_match_win[st]} / {config.total_want_win[st]}',
                            'success', False)
                        RedisIPC.set_running(st, False, config.newmatch)
                    _record_match_history()
                    return True
                if float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType]):
                    config.log(
                        f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                else:
                    config.log(
                        f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                    config.log(f" {scriptType} FIN 2 {config.scriptType}", 'success', False)
                    RedisIPC.set_running(config.scriptType, False, config.newmatch)
                    continue
                config.result = GetResult(driver)
                if config.result == 'WIN':
                    from Functions.MartingaleSequence import finalize_sequence_win
                    finalize_sequence_win(config.scriptType, config.validated_bet.get('montant'), config.validated_bet.get('cote'))
                    config.perte = RedisIPC.get_loss(config.scriptType)
                    config.netprofit = round((float(config.validated_bet.get('montant', 0)) * float(config.validated_bet.get('cote', 0))) - float(config.perte), 2)
                    config.global_match_win[scriptType] = float(config.global_match_win[scriptType]) + float(
                        config.netprofit)
                    config.winmatch[scriptType] = config.winmatch[scriptType] + 1
                    config.log(f"netprofit : {config.netprofit}")
                    RedisIPC.add_gain_to_all(float(config.netprofit), config.newmatch)
                    config.perte = 0
                    RedisIPC.set_loss(config.scriptType, 0, matchname=config.newmatch)
                    total_gain = RedisIPC.get_total_gain(config.newmatch)-RedisIPC.get_total_loss(config.newmatch)
                    config.log(f"Gain total match {config.newmatch}: {total_gain}", 'success', False)

                    config.ScriptConfig(scriptType).reset()
                    config.init_variable()
                    DeleteBet(driver)
                    if float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType]):
                        print("#RECHERCHE INFOS DE MISE")
                        getGlobalPerte()
                        if config.perte == 0:
                            get1setGlobalPerte()
                        if config.perte == 0:
                            config.perte = RedisIPC.deduct_largest(config.newmatch)
                        RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                        config.error = False
                        config.log(
                            f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                        config.log(f"Restart {config.scriptType}", 'success', False)

                    else:
                        config.log(
                            f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                        config.log(f"FIN 6 {config.scriptType}", 'success', False)
                        RedisIPC.set_running(config.scriptType, False, config.newmatch)
                        # Envoi consolidé unique pour tout le match pour CE scriptType ici
                        # (pas à chaque séquence gagnante, cf. MartingaleSequence.py) : il
                        # vient d'atteindre son objectif et ne pariera plus (running=False
                        # ci-dessus, pas de blocage par un sibling contrairement à 15V1/15V2
                        # -- safe de l'appeler une seule fois, ici).
                        from Functions.MartingaleSequence import finalize_match
                        finalize_match(scriptType, config.global_match_win[scriptType])
                        # Tous les scriptTypes ont atteint leur objectif : sortir tout de
                        # suite plutôt que d'attendre la fin du jeu en cours (GetIfGameEnd
                        # plus bas) pour repartir sur une recherche de nouveau match
                        # (demandé le 2026-11-07).
                        all_below_one = all(
                            float(config.global_match_win[st]) >= float(config.total_want_win[st]) for st in
                            config.scriptTypeList)
                        if all_below_one:
                            for st in config.scriptTypeList:
                                config.log(f' {st} Net profit: {config.global_match_win[st]} / {config.total_want_win[st]}',
                                           'success', False)
                                RedisIPC.set_running(st, False, config.newmatch)
                            _record_match_history()
                            return True
                        continue
                else:
                    firstjeu = True
                    FirstGameBet(driver)
        else:
            if str(config.newset) == str(config.set_actuel):  ##SI ON EST SUR LE PROCHAIN SET
                txtlog = " ON EST SUR LE PROCHAIN SET"
                passageset = True
                config.newset = int(config.set_actuel) + 1
                config.log(txtlog, config.newmatch)
                DeleteBet(driver)
                _stale_passageset_count = 0
                continue
            _stale_passageset_count += 1
            if _stale_passageset_count >= _STALE_PASSAGESET_RESYNC:
                config.log(f"newset ({config.newset}) désynchronisé de set_actuel ({config.set_actuel}) depuis {_stale_passageset_count} passages -- resynchronisation forcée", 'warning', False)
                config.newset = int(config.set_actuel)
                _stale_passageset_count = 0
            if firstjeu or int(current_game) != int(config.jeu_actuel):
                print('firstjeu', firstjeu)
                print('current_game', current_game)
                time.sleep(2)
                firstjeu = False
                current_game = config.jeu_actuel
            else:
                config.log('verification du jeu actuel dans tous les script')
                ok = True
                for scriptType in config.scriptTypeList:
                    config.switchScript(scriptType)
                    if float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType]):
                        config.log(f'Net profit: {config.global_match_win[scriptType]}')
                    else:
                        config.log(f'Net profit: {config.global_match_win[scriptType]}')
                        config.log(f"1 FIN {config.scriptType}", 'success', False)
                        RedisIPC.set_running(config.scriptType, False, config.newmatch)
                        continue
                    if not config.validated_bet or int(config.jeu_actuel) > int(config.validated_bet.get('jeu', -1)):
                        ok=False
                        config.log(f"jeu actuel {config.jeu_actuel} non validé par le paris {config.validated_bet}", 'error', False)
                    else:
                        config.log(f"jeu actuel {config.jeu_actuel} validé par le paris {config.validated_bet}", 'success', False)
                if ok:
                    GetIfGameEnd(driver)
        # JEU FINI ON PREPARE LE IPROCHAIN BET
        txtlog = "JEU FINI ON PREPARE LE PROCHAIN BET"
        config.log(txtlog, config.newmatch)
        passageset = False
        current_game = int(config.jeu_actuel)
        for scriptType in config.scriptTypeList:
            config.switchScript(scriptType)
            total_gain = RedisIPC.get_total_gain(config.newmatch)-RedisIPC.get_total_loss(config.newmatch)
            config.log(f"Gain total match {config.newmatch}: {total_gain}", 'success', False)
            # Arrêt individuel par scriptType — objectif global retiré.
            all_below_one = all(
                float(config.global_match_win[st]) >= float(config.total_want_win[st]) for st in
                config.scriptTypeList)
            if all_below_one:
                for st in config.scriptTypeList:
                    config.log(f' {st} Net profit: {config.global_match_win[st]} / {config.total_want_win[st]}',
                               'success', False)

                    RedisIPC.set_running(st, False, config.newmatch)

                _record_match_history()
                return True
            if float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType]):
                config.log(
                    f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                config.perte = 0
            else:
                config.log(
                    f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                config.log(f"FIN 5 {config.scriptType}", 'success', False)
                RedisIPC.set_running(config.scriptType, False, config.newmatch)
                # Ce scriptType a atteint son objectif mais la sortie complète du match
                # reste bloquée tant qu'un AUTRE scriptType a encore une perte en cours
                # (get_total_loss(matchname) > 0, cf. ligne 340) -- sans pause ici, cette
                # branche boucle en continu sans rien faire (spam "FIN 5" toutes les 1-3s,
                # constaté en live le 2026-11-07 sur 300/genaro-alberto-olivieri).
                time.sleep(2)
                continue
            if int(config.jeu_actuel) == 13:
                _attendre_debut_tie_break(driver)
                passageset = True
                break
            elif int(config.jeu_actuel) == 12:
                GetJeuActuel(driver)
                GetIfGameStart(driver)
                while config.score_actuel != "0:0":
                    print('possible tie break, attente debut ...')
                    GetIfGameEnd(driver)
                    GetScoreActuel(driver)
                GetJeuActuel(driver)
                if config.jeu_actuel == 13:
                    _attendre_debut_tie_break(driver)
                passageset = True
                break
            else:
                GetAndPlaceBet(driver)
                print('GetAndPlaceBet')
                print(config.global_match_win)
                if config.error:
                    # GetAndPlaceBet a échoué à trouver/placer le marché (ex: texte de
                    # marché introuvable après plusieurs tentatives, cf. #ERR345) et a
                    # mis config.error -- sans ce retour immédiat, le code continuait
                    # quand même vers GetScoreActuel/GetResult juste en dessous, qui
                    # attendait indéfiniment le résultat d'un pari qui n'a jamais été
                    # réellement envoyé (constaté le 2026-11-20 sur 3P1530 : boucle
                    # infinie "Net profit: 0" après l'erreur, aucune mise réelle posée).
                    continue
            if config.result == 'RUN':
                print('RUN')
                continue
            GetScoreActuel(driver)
            if config.validated_bet:
                vb_jeu = int(config.validated_bet.get('jeu', -1))
                vb_set = int(config.validated_bet.get('set', -1))
                if int(config.jeu_actuel) == vb_jeu - 1 and int(config.set_actuel) == vb_set:
                    print('set du paris supérieur!')
                    DeleteBet(driver)
                    continue
            if config.validated_bet.get('result') is None:
                print('result', config.validated_bet.get('result'))
                GetResult(driver)

            if config.validated_bet.get('result') == 'LOSE':
                config.perte = RedisIPC.get_loss(config.scriptType)
                if config.perte == 0:
                    get1setGlobalPerte()
                    RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                if config.perte == 0:
                    getGlobalPerte()
                    RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                # VÉRIFCATION DU SET ACTUEL
                GetScoreActuel(driver)
                if not config.set_actuel:
                    config.error = True
                config.log('set ' + str(config.set_actuel) + ' - nex set ' + str(config.newset))
                if str(int(config.newset) - 1) == str(config.set_actuel):  ## si on est toujours sur le meme set
                    config.log('on est toujours sur le meme set', config.newmatch)
                    ##VALIDATION DU PARIS SI SCORE OK
                    validate_bet = False
                    tentative = 0
                    while not validate_bet and not config.error and tentative < 3:
                        # VÉRIFICATION DU SCORE ACTUEL
                        tentative = tentative + 1
                        print('tentative validation ' + str(tentative))
                        if ValidationDuParis(driver, True):
                            validate_bet = True
                        else:
                            FirstGameBet(driver)
                            validate_bet = True
                            firstjeu = True
                            current_game = int(config.jeu_actuel)
                elif str(config.newset) == str(config.set_actuel):  ##SI ON EST SUR LE PROCHAIN SET
                    txtlog = " ON EST SUR LE PROCHAIN SET"
                    passageset = True
                    config.newset = int(config.set_actuel) + 1
                    for scriptType in config.scriptTypeList:
                        config.switchScript(scriptType)
                        if config.validated_bet.get('montant'):
                            config.perte -= float(config.validated_bet.get('montant'))
                            if RedisIPC:
                                RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                    config.log(txtlog, config.newmatch)
                    print('Revert perte : ', config.perte)
                    DeleteBet(driver)
                    txtlog = 'Wait 30 sec'
                    config.log(txtlog, config.newmatch)
                    break
                else:
                    print("ERROR : ecup set " + str(config.set_actuel))
                    config.error = True
            elif config.validated_bet.get('result') == 'WIN':
                from Functions.MartingaleSequence import finalize_sequence_win
                finalize_sequence_win(config.scriptType, config.validated_bet.get('montant'), config.validated_bet.get('cote'))
                config.perte = RedisIPC.get_loss(config.scriptType)
                config.netprofit = round((float(config.validated_bet.get('montant', 0)) * float(config.validated_bet.get('cote', 0))) - float(config.perte), 2)
                config.global_match_win[scriptType] = float(config.global_match_win[scriptType]) + float(
                    config.netprofit)
                config.winmatch[scriptType] = config.winmatch[scriptType] + 1
                config.log(f"netprofit : {config.netprofit}")

                RedisIPC.add_gain_to_all(float(config.netprofit), config.newmatch)
                config.perte = 0
                RedisIPC.set_loss(config.scriptType, 0, matchname=config.newmatch)
                total_gain = RedisIPC.get_total_gain(config.newmatch)-RedisIPC.get_total_loss(config.newmatch)
                config.log(f"Gain total match {config.newmatch}: {total_gain}", 'success', False)

                config.ScriptConfig(scriptType).reset()
                config.init_variable()
                DeleteBet(driver)
                if float(config.global_match_win[scriptType]) < float(config.total_want_win[scriptType]):

                    print("#RECHERCHE INFOS DE MISE")
                    getGlobalPerte()
                    if config.perte == 0:
                        get1setGlobalPerte()
                    if config.perte == 0:
                        config.perte = RedisIPC.deduct_largest(config.newmatch)
                    RedisIPC.set_loss(config.scriptType, config.perte, matchname=config.newmatch)
                    config.error = False
                    config.log(
                        f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                    config.log(f"Restart {config.scriptType}", 'success', False)
                    # VÉRIFCATION DU SET ACTUEL
                    GetScoreActuel(driver)
                    if not config.set_actuel:
                        config.error = True
                    config.log('set ' + str(config.set_actuel) + ' - nex set ' + str(config.newset))
                    if str(int(config.newset) - 1) == str(config.set_actuel):  ## si on est toujours sur le meme set
                        config.log('on est toujours sur le meme set', config.newmatch)
                        ##VALIDATION DU PARIS SI SCORE OK
                        validate_bet = False
                        tentative = 0
                        while not validate_bet and not config.error and tentative < 3:
                            # VÉRIFICATION DU SCORE ACTUEL
                            tentative = tentative + 1
                            print('tentative validation ' + str(tentative))
                            if ValidationDuParis(driver, True):
                                validate_bet = True
                            else:
                                FirstGameBet(driver)
                                validate_bet = True
                                # firstjeu = True
                                current_game = int(config.jeu_actuel)
                    current_game = int(config.jeu_actuel)
                else:
                    config.log(
                        f' {scriptType} Net profit: {config.global_match_win[scriptType]} / {config.total_want_win[scriptType]}')
                    config.perte = 0
                    config.log(f"FIN 7 {config.scriptType}", 'success', False)
                    RedisIPC.set_running(config.scriptType, False, config.newmatch)
                    # Envoi consolidé unique pour tout le match pour CE scriptType (pas à
                    # chaque séquence gagnante, cf. MartingaleSequence.py).
                    from Functions.MartingaleSequence import finalize_match
                    finalize_match(scriptType, config.global_match_win[scriptType])
                    # Tous les scriptTypes ont atteint leur objectif : sortir tout de
                    # suite plutôt que d'attendre la fin du jeu en cours pour repartir
                    # sur une recherche de nouveau match (demandé le 2026-11-07).
                    all_below_one = all(
                        float(config.global_match_win[st]) >= float(config.total_want_win[st]) for st in
                        config.scriptTypeList)
                    if all_below_one:
                        for st in config.scriptTypeList:
                            config.log(f' {st} Net profit: {config.global_match_win[st]} / {config.total_want_win[st]}',
                                       'success', False)
                            RedisIPC.set_running(st, False, config.newmatch)
                        _record_match_history()
                        return True

        if not GetIfMatchPage(driver):
            config.error = True
            break
    config.switchScript('4315A')
    print("update : " + config.newmatch)
    # Sauvegarder les gains finaux par scriptType avant la remise à zéro ci-dessous —
    # sinon cette donnée est perdue définitivement (cf. dashboard.py, récap historique).
    _record_match_history()
    for i in config.scriptTypeList:
        config.switchScript(i)
        RedisIPC.set_running(config.scriptType, False, config.newmatch)

        print('perte', config.perte)
        # Séquence martingale abandonnée en cours (abort opérationnel, pas un gain) --
        # envoyer le pari consolidé "perdu" avant de remettre perte/historique à zéro,
        # sinon les jeux déjà joués ne sont jamais reportés (cf. MartingaleSequence.py).
        if config.error and RedisIPC.get_loss(i) > 0:
            from Functions.MartingaleSequence import finalize_sequence_lost
            finalize_sequence_lost(i)
        #DispatchPerte()
        config.ScriptConfig(i).reset()
        config.init_variable()
        config.global_match_win[i] = 0.0  # Initialize win counter for script type (float)
        config.winmatch[i] = 0  # Initialize match counter for script type
    if hasattr(config, 'market_fail_count'):
        config.market_fail_count = {}
    try:
        from Functions.TelegramBetsAPI import flush_api_result_queue
        flush_api_result_queue()
    except Exception:
        pass
    RedisIPC.reset_gain(config.newmatch)
    config.all_scores = {}
    # Supprimer le match de la base de données
    match_manager.remove_match(config.newmatch)

    # Nettoyer le script en cours (clé de famille stable, cf. commentaire en haut de
    # cette fonction)
    script_manager.stop_script(config.bot_family, config.script_num)

    DeleteBet(driver)
    return True
