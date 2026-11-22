import os
import sys
import time

from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.wait import WebDriverWait

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from Functions.DeleteBet import DeleteBet
from Functions.GetScoreActuel import GetScoreActuel
from Functions.getTextFromImageGPT import compare_selection


def GetBetOld(driver, nextBet=False, selection='', mobile=False):
    config.log("RECHERCHE DES PARIS " + config.scriptType + "....", 'info', False, 2)
    if config.scriptType in config.allScriptType and config.scriptType != '1SET' and config.scriptType != 'QT' and config.scriptType != 'QTV2':
        GetScoreActuel(driver)
        DeleteBet(driver)
    if nextBet:
        jeu = int(config.jeu_actuel) + 1
        point = int(config.point_actuel) + 1
        # print('jeu next bet ', jeu)
    else:
        jeu = config.jeu_actuel
        point = config.point_actuel
    
    if_get_jeu = False
    clic = False
    tentative_clic = 0
    sType = selection

    # print('i '+str(i))
    while not clic and tentative_clic < 5:
        if config.scriptType in ['15V1', '15V2']:
            GetScoreActuel(driver)
            if nextBet:
                jeu = int(config.jeu_actuel)
                point = int(config.point_actuel) + 1
                # print('jeu next bet ', jeu)
            else:
                jeu = config.jeu_actuel
                point = config.point_actuel
        if config.scriptType in config.allScriptType and config.scriptType != '1SET' and config.scriptType != 'QT' and config.scriptType != 'QTV2':
            from Functions.BridgeAdapter import bridge_active
            if bridge_active():
                from websocket_server import bridge
                ball_result = bridge.read_ball_indicator()
                # Shim liste pour rester compatible avec les `len(first_player) > 0` ci-dessous,
                # sans toucher à la logique de décision par scriptType (inchangée).
                first_player = [True] if ball_result.get('hasBall') else []
            else:
                scoreboard_player = driver.find_elements(By.CLASS_NAME,
                                                         config.classes['scoreboard_player_score'][config.site_type])
                scoreboard_player1 = \
                    scoreboard_player[0].find_elements(By.CLASS_NAME, config.classes['ball_container'][config.site_type])[0]
                first_player = scoreboard_player1.find_elements(By.CLASS_NAME,
                                                                config.classes['score_ball'][config.site_type])
            if config.scriptType == '4030' or config.scriptType == '4015' or config.scriptType == '400':
                # Format sType corrige le 2026-10-17 : l'ancien texte ("Joueur X va
                # gagner le Jeu N 40-30") ne correspondait a RIEN sur la page reelle
                # -- le vrai texte DOM (verifie en conditions reelles) est
                # "Jeu N 40+:30, Joueur X" (score inverse pour le joueur 2, comme
                # GetBetNew.py deja corrige le 2026-10-16). select_market_by_text
                # fait un match par inclusion de sous-chaine (1xbet.js), donc un
                # format completement different ne matchait jamais -- "introuvable"
                # systematique quel que soit le numero de jeu.
                if (len(first_player) > 0 and not nextBet) or (len(first_player) == 0 and nextBet):
                    first_player = 1
                    if config.scriptType == '4030':
                        config.win_type = ['40:30']
                        sType = f"Jeu {config.looking_game} 40+:30, Joueur {first_player}"
                    elif config.scriptType == '4015':
                        config.win_type = ['40:15']  # inversé
                        sType = f"Jeu {config.looking_game} 40+:15, Joueur {first_player}"
                    elif config.scriptType == '400':
                        config.win_type = ['40:0']  # inversé
                        sType = f"Jeu {config.looking_game} 40+:0, Joueur {first_player}"
                else:
                    first_player = 2
                    if config.scriptType == '4030':
                        config.win_type = ['30:40']  # inversé
                        sType = f"Jeu {config.looking_game} 30:40+, Joueur {first_player}"
                    elif config.scriptType == '4015':
                        config.win_type = ['15:40']  # inversé
                        sType = f"Jeu {config.looking_game} 15:40+, Joueur {first_player}"
                    elif config.scriptType == '400':
                        config.win_type = ['0:40']  # inversé
                        sType = f"Jeu {config.looking_game} 0:40+, Joueur {first_player}"
            if config.scriptType in ('3P400', '3P3015', '3P1530', '3P040', 'AT4015', 'AT1540'):
                # Marchés "Score du jeu. Après 3/4 points." -- le texte cliqué (sType) est
                # le libellé fixe du marché, inchangé quel que soit le serveur. MAIS
                # win_type est comparé par GetResult.py à config.score_actuel, qui est
                # TOUJOURS en ordre fixe joueur1:joueur2 (cf. GetScoreActuel.py) -- et le
                # libellé du marché est lui exprimé du point de vue du SERVEUR (confirmé
                # par l'utilisateur le 2026-11-21 : win_type de 3P3015 dépend de si le
                # serveur est joueur 1 ou joueur 2). Il faut donc convertir, comme pour
                # 400/4015/4030 ci-dessus (même logique first_player/nextBet -- nextBet
                # est toujours True ici, cf. GetAndPlaceBet.py, donc on prédit le serveur
                # du jeu+1, pas le serveur actuel).
                _SCORE_LABEL_153040 = {
                    '3P400': '40-0', '3P3015': '30-15', '3P1530': '15-30', '3P040': '0-40',
                    'AT4015': '40-15', 'AT1540': '15-40',
                }
                _WIN_TYPE_SERVEUR_153040 = {
                    '3P400': '40:0', '3P3015': '30:15', '3P1530': '15:30', '3P040': '0:40',
                    'AT4015': '40:15', 'AT1540': '15:40',
                }
                sType = f"Jeu {jeu}, {_SCORE_LABEL_153040[config.scriptType]}"
                score_serveur, score_receveur = _WIN_TYPE_SERVEUR_153040[config.scriptType].split(':')
                if (len(first_player) > 0 and not nextBet) or (len(first_player) == 0 and nextBet):
                    config.win_type = f"{score_serveur}:{score_receveur}"  # joueur 1 sert
                else:
                    config.win_type = f"{score_receveur}:{score_serveur}"  # joueur 2 sert
            if config.scriptType == '030':
                sType = f"Jeu {jeu}, Receveur va mener 30-0"
                # print(sType)
                if (len(first_player) > 0 and not nextBet) or (len(first_player) == 0 and nextBet) or (
                        len(first_player) > 0 and int(config.jeu_actuel) == int(config.looking_game)):
                    first_player = 1

                    if config.scriptType == '030':
                        config.win_type = '0:30'  # inversé
                else:
                    first_player = 2
                    if config.scriptType == '030':
                        config.win_type = '30:0'  # inversé
            if config.scriptType == '015':
                if (len(first_player) > 0 and not nextBet) or (len(first_player) == 0 and nextBet) or (
                        len(first_player) > 0 and int(config.jeu_actuel) == int(config.looking_game)):
                    first_player = 2
                    config.win_type = '0:15'  # inversé
                else:
                    first_player = 1
                    config.win_type = '15:0'  # inversé
                sType = f"V{first_player} Point 1 Dans le Jeu {jeu}"
                # print(sType)
            if config.scriptType == '150':
                if (len(first_player) > 0 and not nextBet) or (len(first_player) == 0 and nextBet) or (
                        len(first_player) > 0 and int(config.jeu_actuel) == int(config.looking_game)):
                    first_player = 1
                    config.win_type = '15:0'  # inversé
                else:
                    first_player = 2
                    config.win_type = '0:15'  # inversé
                sType = f"V{first_player} Point 1 Dans le Jeu {jeu}"
                # print(sType)
            # 15V1 = LE SERVEUR gagne son point, 15V2 = LE RECEVEUR gagne le
            # point — basé directement sur l'indicateur balle au service
            # (`first_player`), PAS sur une position fixe favori/non-favori.
            # Le favori/non-favori change de rôle serveur/receveur à chaque
            # jeu (le service tourne), donc cibler une position fixe pour
            # tout le match rendait la martingale biaisée (un pari "15V2"
            # pouvait tomber sur un jeu où le non-favori servait, où il est
            # simplement favorisé à gagner le point sans rapport avec la
            # stratégie de break visée). Correction demandée le 2026-11-06
            # (remplace la logique position fixe du 2026-10-28).
            #
            # IMPORTANT : contrairement à 150/015 ci-dessus, on n'utilise PAS
            # l'inversion "nextBet" ici (qui sert à PRÉDIRE le serveur du
            # PROCHAIN jeu avant qu'il ne commence). GetAndPlaceBet.py appelle
            # toujours GetBet(driver, True) pour 15V1/15V2 -- avec nextBet
            # toujours vrai, la condition "len(first_player)==0 and nextBet"
            # s'activait à CHAQUE fois que le joueur 1 n'avait pas la balle et
            # forçait quand même first_player=1, cassant l'alternance du
            # service entre jeux consécutifs (bug confirmé en live le
            # 2026-11-06 : jeu 1 et jeu 2 du même set avaient le même
            # winscore, alors que le service alterne toujours à chaque jeu).
            # 15V1/15V2 veulent le serveur du jeu EN COURS (lu point par
            # point, jamais une prédiction), donc lecture directe de
            # l'indicateur, sans inversion.
            if config.scriptType == '15V1':
                first_player = 1 if len(first_player) > 0 else 2
                config.win_type = first_player
                sType = f"V{first_player} Point {point} Dans le Jeu {config.jeu_actuel}"
                config.looking_point = point
                config.looking_game = config.jeu_actuel

            if config.scriptType == '15V2':
                first_player = 2 if len(first_player) > 0 else 1
                config.win_type = first_player
                sType = f"V{first_player} Point {point} Dans le Jeu {config.jeu_actuel}"
                config.looking_point = point
                config.looking_game = config.jeu_actuel

                # print(sType)
            if config.scriptType == '300':
                sType = f"Jeu {jeu}, Serveur va mener 30-0"
                if (len(first_player) > 0 and not nextBet) or (len(first_player) == 0 and nextBet):
                    first_player = 1
                    config.win_type = '30:0'  # inversé
                else:
                    first_player = 2
                    config.win_type = '0:30'  # inversé
            if config.scriptType == 'BREAK':

                if (len(first_player) > 0 and not nextBet) or (len(first_player) == 0 and nextBet):
                    first_player = 2
                    config.win_type = ['0:40', '15:40', '30:40', '40:A']
                else:
                    first_player = 1
                    config.win_type = ['40:0', '40:15', '40:30', 'A:40']
                sType = f"Game {jeu} - W{first_player}"
                sType = f"Jeu {jeu} - V{first_player}"
            if config.scriptType == 'HOLD':

                if (len(first_player) > 0 and not nextBet) or (len(first_player) == 0 and nextBet):
                    first_player = 1
                    config.win_type = ['40:0', '40:15', '40:30', 'A:40']
                else:
                    first_player = 2
                    config.win_type = ['0:40', '15:40', '30:40', '40:A']
                sType = f"Game {jeu} - W{first_player}"
                sType = f"Jeu {jeu} - V{first_player}"
            if config.scriptType == "40A":
                sType = f"Jeu {jeu}: 40-40 - Oui"  # signe : collé au num du jeu
                config.win_type = '40:40'
            elif config.scriptType == "30A":
                sType = f"Jeu {jeu} 30-30 - Oui"  # pas de :
                config.win_type = '30:30'
            elif config.scriptType == "15A":
                sType = f"Jeu {jeu} 15-15 - Oui"  # pas de  :
                config.win_type = '15:15'

            if config.scriptType == '6P':
                sType = f"Jeu {jeu}, 6"
                config.win_type = ['40:30', '30:40']  # inversé
            if config.scriptType == '5P':
                sType = f"Jeu {jeu}, 5"
                config.win_type = ['40:15', '15:40']  # inversé
            if config.scriptType == '4P':
                sType = f"Jeu {jeu}, 4"
                config.win_type = ['40:0', '0:40']  # inversé
            if config.scriptType == "1SET":
                sType = config.win_type

            from Functions.BridgeAdapter import bridge_active
            if bridge_active():
                from websocket_server import bridge
                bridge_result = bridge.select_market_by_text(sType)
                if not bridge_result.get('success'):
                    candidates = bridge_result.get('candidates') or []
                    if candidates:
                        bet_list = '[' + ','.join(candidates) + ']'
                        matched = compare_selection(config.match_name, sType, bet_list)
                        if matched and matched != 'false':
                            sType = matched
                            bridge_result = bridge.select_market_by_text(sType)
                if bridge_result.get('success'):
                    if bridge_result.get('cote'):
                        config._bridge_last_cote = bridge_result.get('cote')
                    clic = True
                    config._bridge_market_locked = False
                    return clic
                # Marché présent mais temporairement verrouillé (cote suspendue) : à
                # distinguer d'un marché absent — ne doit pas compter comme "jamais
                # affiché" pour le retrait définitif du scriptType (cf. FisrtGameBet.py).
                config._bridge_market_locked = (bridge_result.get('error') == 'market_locked')
                tentative_clic += 1
                continue

            if config.site_type == 'mobile_site':
                x_path = (
                        '//ul[contains(@class, "game-markets-group__list")]'
                        '//li//button[contains(@class, "game-markets-group__market") and .//span[contains(@class, "ui-market__name") and contains(text(), "' + str(
                    sType) + '")]]'
                )
            else:
                x_path = (
                        '//div[contains(@class, "bet_group_col")]'
                        '//div[not(contains(@style, "display: none;"))]'
                        '//div[contains(@class, "bet-inner") and not(contains(@class, "blockSob"))]'
                        '//span[contains(text(), "' + str(sType) + '")]'
                )
            # TODO le xpath direct sur le mtodu bouton ne ofnctionne plus
        else:
            x_path = (
                    '//div[contains(@class, "bet_group_col")]'
                    '//div[not(contains(@style, "display: none;"))]'
                    '//div[contains(@class, "bet-inner") and not(contains(@class, "blockSob"))]'
                    '//span[contains(text(), "' + str(sType) + '")]'
            )
        # print('sType', sType)
        try:
            # print('tentative_clic', tentative_clic)
            # print('site_type', config.site_type)
            search_text = f"Jeu {jeu} {sType} - Oui"
            # print(f"Searching for: '{search_text}'")
            # print(f"XPath: {x_path}")
            if tentative_clic < 2 and config.site_type != 'mobile_site':

                element = WebDriverWait(driver, 5).until(
                    EC.presence_of_element_located((By.XPATH, x_path))
                )
            else:
                x_path = (
                    '//ul[contains(@class, "game-markets-group__list")]'
                    '//li//button[contains(@class, "game-markets-group__market")]'
                )
                list_of_bet_type = driver.find_elements(By.XPATH, x_path)
                bet_list = []
                betclic = False

                for bet in list_of_bet_type:
                    try:
                        if config.site_type == 'mobile_site':
                            bet_text = bet.find_element(By.CLASS_NAME, 'ui-market__name').text
                            # print('bet_text', bet_text)
                        else:
                            bet_text = bet.find_element(By.CLASS_NAME, 'bet_type').text
                        if bet_text.strip() and sType.lower() in bet_text.strip().lower():  # Only append if bet_text is not empty
                            bet.click()
                            betclic = True
                            # print('clic ok')
                            break
                    except Exception as e:
                        continue
                if not betclic:
                    for bet in list_of_bet_type:
                        try:
                            if config.site_type == 'mobile_site':
                                bet_text = bet.find_element(By.CLASS_NAME, 'ui-market__name').text
                            else:
                                bet_text = bet.find_element(By.CLASS_NAME, 'bet_type').text
                            if bet_text.strip():  # Only append if bet_text is not empty
                                bet_list.append(bet_text)
                        except Exception as e:
                            continue
                    bet_list = '[' + ','.join(bet_list) + ']'
                    sType = compare_selection(config.match_name, sType, bet_list)
                    if sType:
                        for bet in list_of_bet_type:
                            try:
                                if config.site_type == 'mobile_site':
                                    bet_text = bet.find_element(By.CLASS_NAME, 'ui-market__name').text
                                else:
                                    bet_text = bet.find_element(By.CLASS_NAME, 'bet_type').text
                                if bet_text.strip() and sType.lower() in bet_text.strip().lower():  # Only append if bet_text is not empty
                                    bet.click()
                                    betclic = True
                                    break
                            except Exception as e:
                                continue

                    else:
                        return False
                if betclic:
                    try:
                        if config.site_type == 'mobile_site':
                            class_name = 'quick-coupon-events-card'
                        else:
                            class_name = 'cpn-bet-market__label'
                        print('class_nameclass_name', class_name)
                        element = WebDriverWait(driver, 10).until(
                            EC.presence_of_element_located((By.CLASS_NAME, class_name))
                        )
                    except Exception as e:
                        config.log(f'Pas de paris affiché!{e}', 'error', True, 2)
                        tentative_clic += 1
                        return False
                    else:
                        time.sleep(1)
                        cpn_bet_market_label = driver.find_element(By.CLASS_NAME, class_name).text
                        # print('sType', sType)
                        # print('cpn_bet_market_label', cpn_bet_market_label)
                        if sType.lower() in cpn_bet_market_label.lower():
                            config.log('JEU TROUVÉ! : ' + cpn_bet_market_label, 'success', False, 2)
                            # print('click ok ok ')
                            clic = True
                            return clic
                        else:
                            tentative_clic += 1
                            DeleteBet(driver)
                else:
                    return False

        except Exception as e:
            tentative_clic += 1
            config.log(f'error recup lin #ERR345 jeu : {jeu}, stype : {sType} {e}', 'error', False)
    return False


if __name__ == "__main__":
    import sys
    from websocket_server import start_bridge
    from Functions.GetSetActuel import GetSetActuel
    from Functions.GetJeuActuel import GetJeuActuel

    start_bridge(wait_timeout=15)
    config.site_type = 'mobile_site'
    config.scriptType = sys.argv[1] if len(sys.argv) > 1 else '30A'
    GetSetActuel(None)
    GetJeuActuel(None)
    config.looking_game = int(config.jeu_actuel)
    print("scriptType:", config.scriptType, "set_actuel:", config.set_actuel, "jeu_actuel:", config.jeu_actuel)
    print("GetBetOld:", GetBetOld(None))
    print("cote:", getattr(config, '_bridge_last_cote', None))
