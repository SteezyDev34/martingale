import json
import os
import re
import time
from datetime import date, datetime

import requests
from urllib.parse import quote_plus
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from unidecode import unidecode

import config

# Fichier de cache partagé pour toutes les stats tennis
CACHE_FILE = "tennis_stats_cache.json"
# Fichier de log pour les joueurs non trouvés
PLAYERS_NOT_FOUND_LOG = "players_not_found.log"


def log_player_not_found(player_name, function_name=""):
    """
    Enregistre dans un fichier de log les joueurs qui ne sont pas trouvés.
    
    Args:
        player_name (str): Nom du joueur non trouvé
        function_name (str): Nom de la fonction qui a appelé le log (optionnel)
    """
    # Créer le répertoire Logs s'il n'existe pas
    os.makedirs("Logs", exist_ok=True)

    # Préparer le message de log avec timestamp
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log_message = f"[{timestamp}] Joueur non trouvé: {player_name}"
    if function_name:
        log_message += f" (fonction: {function_name})"
    log_message += "\n"

    # Écrire dans le fichier de log
    try:
        with open(PLAYERS_NOT_FOUND_LOG, "a", encoding="utf-8") as f:
            f.write(log_message)
    except Exception as e:
        config.log(f"Erreur lors de l'écriture du log")


def load_cache():
    """
    Charge le cache JSON depuis CACHE_FILE.
    - Si le fichier n'existe pas ou est vide, renvoie {}.
    - Si le JSON est invalide, renvoie {} sans lever d'erreur.
    """
    # 1. Fichier absent ou vide → cache vide
    if not os.path.isfile(CACHE_FILE) or os.path.getsize(CACHE_FILE) == 0:
        return {}

    # 2. Lecture protégée
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            # print("Cache chargé :", data)  # print facultatif pour debug
            return data
    except json.JSONDecodeError:
        # JSON corrompu ou vide → retour d'un cache vide
        print("Attention : cache JSON invalide, on repart avec {}")
        return {}
    except Exception as e:
        # Autre erreur d'I/O (permissions, etc.)
        print(f"Erreur lecture cache ({e}), retour de {{}}")
        return {}


def save_cache(cache):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


# Initialise cache en mémoire
cache = load_cache()

global headers
headers = {
    'X-RapidAPI-Key': 'ef2b13642dmshf1d9ccde3c85691p1e0f03jsn54d169ef64f5',
    'X-RapidAPI-Host': 'ultimate-tennis1.p.rapidapi.com'
}

today = date.today().isoformat()

# Mises à jour quotidiennes ATP et WTA rankings
if cache.get('atp_ranking_date') != today:
    try:
        resp = requests.get("https://ultimate-tennis1.p.rapidapi.com/live_leaderboard/450", headers=headers)
        data = resp.json().get('data', [])
        cache['atp_ids'] = [f"{p['Name'].split('.')[-1].strip()}|{p['id']}" for p in data]
        cache['atp_ranking_date'] = today
        save_cache(cache)
    except:
        pass

if cache.get('wta_ranking_date') != today:
    try:
        resp = requests.get("https://ultimate-tennis1.p.rapidapi.com/rankings/wta/singles/1000/current",
                            headers=headers)
        data = resp.json().get('data', [])
        cache['wta_ids'] = [f"{p['name'].strip()}|{p['ID']}" for p in data]
        cache['wta_ranking_date'] = today
        save_cache(cache)
    except:
        pass


# Utilitaires pour récupérer les ID depuis le cache

def getPlayerApiId(playerName):
    name = unidecode(playerName).strip().lower()
    for entry in cache.get('atp_ids', []):
        n, pid = entry.lower().split('|')
        if n in name:
            return pid
    return None


def getPlayerWtaApiId(playerName):
    lastname = unidecode(playerName).split()[-1].lower()
    for entry in cache.get('wta_ids', []):
        n, pid = entry.lower().split('|')
        if n.split()[-1] == lastname:
            return pid
    return None


# Probabilité 40-40 via API Ultimate Tennis

def get_proba_40A(playerName1, playerName2, cat='atp', surface='hard'):
    # Initialise cache en mémoire
    cache = load_cache()
    p1_key = f"player_{unidecode(playerName1).strip().lower().replace('-', ' ')}_40-40"
    p2_key = f"player_{unidecode(playerName2).strip().lower().replace('-', ' ')}_40-40"
    print(p1_key)
    print(p2_key)
    if p1_key in cache and p2_key in cache:
        print('proba found in cache')
        return cache[p1_key] + cache[p2_key]
    id1 = getPlayerApiId(playerName1)
    id2 = getPlayerApiId(playerName2)
    if not id1 or not id2:
        return 0.0
    url1 = f"https://ultimate-tennis1.p.rapidapi.com/player_stats/{cat}/{id1}/2024/{surface}"
    url2 = f"https://ultimate-tennis1.p.rapidapi.com/player_stats/{cat}/{id2}/2024/{surface}"
    try:
        d1 = requests.get(url1, headers=headers).json()
        time.sleep(1)
        d2 = requests.get(url2, headers=headers).json()
        time.sleep(1)
        svc1 = d1['ServiceRecordStats']['ServicePointsWonPercentage'] / 100
        ret1 = d1['ReturnRecordStats']['ReturnPointsWonPercentage'] / 100
        svc2 = d2['ServiceRecordStats']['ServicePointsWonPercentage'] / 100
        ret2 = d2['ReturnRecordStats']['ReturnPointsWonPercentage'] / 100
        prob1 = svc1 * ret1
        prob2 = svc2 * ret2
        cache[f"player_{playerName1.lower()}_40-40"] = prob1
        cache[f"player_{playerName2.lower()}_40-40"] = prob2
        save_cache(cache)
        return prob1 + prob2
    except:
        return 0.0


# Probabilité 40-40 via API WTA

def get_wta_proba_40A(playerName1, playerName2):
    # Initialise cache en mémoire
    cache = load_cache()
    p1_key = f"player_{unidecode(playerName1).strip().lower().replace('-', ' ')}_40-40"
    p2_key = f"player_{unidecode(playerName2).strip().lower().replace('-', ' ')}_40-40"
    print(p1_key)
    print(p2_key)
    if p1_key in cache and p2_key in cache:
        print('proba found in cache')
        return cache[p1_key] + cache[p2_key]
    pid1 = getPlayerWtaApiId(playerName1)
    pid2 = getPlayerWtaApiId(playerName2)
    if not pid1 or not pid2:
        return 0.0
    url1 = f"https://ultimate-tennis1.p.rapidapi.com/player_stats/wta/{pid1}/2024"
    url2 = f"https://ultimate-tennis1.p.rapidapi.com/player_stats/wta/{pid2}/2024"
    try:
        d1 = requests.get(url1, headers=headers).json()
        time.sleep(1)
        d2 = requests.get(url2, headers=headers).json()
        time.sleep(1)
        svc1 = d1['player_data'][0]['service_points_won_percent'] / 100
        ret1 = d1['player_data'][0]['return_points_won_percent'] / 100
        svc2 = d2['player_data'][0]['service_points_won_percent'] / 100
        ret2 = d2['player_data'][0]['return_points_won_percent'] / 100
        prob1 = svc1 * ret1
        prob2 = svc2 * ret2
        cache[f"player_{playerName1.lower()}_40-40"] = prob1
        cache[f"player_{playerName2.lower()}_40-40"] = prob2
        save_cache(cache)
        return prob1 + prob2
    except:
        return 0.0


# Désactiver les avertissements liés à la désactivation de la vérification SSL
import warnings
from urllib3.exceptions import InsecureRequestWarning

warnings.simplefilter('ignore', InsecureRequestWarning)


def get_wta_proba_40A_sofascore(playerName1, playerName2):
    # Initialise cache en mémoire
    print("===== DÉBUT FONCTION get_wta_proba_40A_sofascore =====")
    line = 1
    print(f"Joueurs: {playerName1} vs {playerName2}")
    line += 1
    cache = load_cache()
    p1_key = f"player_{unidecode(playerName1).strip().lower().replace('-', ' ')}_40-40"
    p2_key = f"player_{unidecode(playerName2).strip().lower().replace('-', ' ')}_40-40"
    if p1_key in cache and p2_key in cache:
        result = cache[p1_key] + cache[p2_key]
        # return result

    print("Recherche des IDs des joueurs via API...")
    line += 1
    url1 = f"https://api.auxotracker.fr/api/sports/2/teams/search?search={playerName1.replace(' ', '+')}"
    url2 = f"https://api.auxotracker.fr/api/sports/2/teams/search?search={playerName2.replace(' ', '+')}"
    try:
        print(f"Requête API pour {playerName1}: {url1}")
        line += 1
        print(f"Requête API pour {playerName2}: {url2}")
        line += 1
        # Désactiver la vérification SSL pour les certificats auto-signés
        def get_json_with_retry(url, playerName, max_attempts=3, delay=5):
            for attempt in range(max_attempts):
                resp = requests.get(url, headers=headers, verify=False)
                print(f"Tentative {attempt+1}/{max_attempts} pour {playerName}, statut: {resp.status_code}")
                if resp.status_code == 429:
                    print(f"429 Too Many Requests pour {playerName}, attente {delay}s...")
                    time.sleep(delay)
                    continue
                try:
                    if resp.ok and resp.text.strip():
                        return resp.json()
                    else:
                        print(f"Réponse vide ou non-JSON pour {playerName}: {resp.text}")
                        return {}
                except Exception as e:
                    print(f"Erreur JSON pour {playerName}: {e}, contenu: {resp.text}")
                    return {}
            print(f"Échec après {max_attempts} tentatives pour {playerName}")
            return {}

        d1 = get_json_with_retry(url1, playerName1)
        d2 = get_json_with_retry(url2, playerName2)
       

        # Vérifier si des résultats ont été trouvés
        if not d1.get('data') or len(d1['data']) == 0:
            print(f"Aucun résultat trouvé pour {playerName1}")
            line += 1
            log_player_not_found(playerName1, "get_wta_proba_40A_sofascore")
        if not d2.get('data') or len(d2['data']) == 0:
            print(f"Aucun résultat trouvé pour {playerName2}")
            line += 1
            log_player_not_found(playerName2, "get_wta_proba_40A_sofascore")

        # Sélectionner le joueur individuel (non double) si possible
        pid1 = None
        for player in d1['data']:
            # Éviter les équipes de double (contiennent souvent '/')
            if '/' not in player.get('name', ''):
                # pid1 = player.get('sofascore_id')
                pid1 = player.get('id')
                break

        pid2 = None
        for player in d2['data']:
            if '/' not in player.get('name', ''):
                # pid2 = player.get('sofascore_id')
                pid2 = player.get('id')
                break

        # Si aucun joueur individuel n'a été trouvé, utiliser le premier résultat
        if pid1 is None and d1['data']:
            # pid1 = d1['data'][0]['sofascore_id']
            pid1 = d1['data'][0]['id']
            print(f"Aucun joueur individuel trouvé pour {playerName1}, utilisation du premier résultat (ID: {pid1})")
            line += 1

        if pid2 is None and d2['data']:
            # pid2 = d2['data'][0]['sofascore_id']
            pid2 = d2['data'][0]['id']
            print(f"Aucun joueur individuel trouvé pour {playerName2}, utilisation du premier résultat (ID: {pid2})")
            line += 1

        if not pid1 and not pid2:
            print("Impossible de récupérer les IDs des joueurs")
            line += 1
            config.log_clear_line(line)
            return 0.0
    except Exception as e:
        config.log(f"Erreur lors de la récupération des IDs", 'warning')
        if config.devMode:
            config.log(f"Détails de l'erreur: {e}", 'warning')
        config.log_clear_line(line)
        # Ajouter un avertissement sur la désactivation de la vérification SSL
        return 0.0
    else:
        # url1 = f"https://www.sofascore.com/api/v1/team/{pid1}/year-statistics/2025"
        # url2 = f"https://www.sofascore.com/api/v1/team/{pid2}/year-statistics/2025"
        url1 = f"https://api.auxotracker.fr/api/stats/tennis/player/{pid1}"
        url2 = f"https://api.auxotracker.fr/api/stats/tennis/player/{pid2}"
        try:
            json_data = requests.get(url1, headers=headers, verify=False).json()
            d1 = json_data.get('data', {})  # ou {} ou [] selon ce que tu attends
            json_data = requests.get(url2, headers=headers, verify=False).json()
            d2 = json_data.get('data', {})  # ou {} ou [] selon ce que tu attends
            # Calcul des statistiques globales pour le joueur 1
            total_first_serve_points_scored1 = 0
            total_first_serve_points_total1 = 0
            total_second_serve_points_scored1 = 0
            total_second_serve_points_total1 = 0
            total_break_points_scored1 = 0
            total_break_points_total1 = 0

            # Parcourir toutes les surfaces pour le joueur 1
            for i, stat in enumerate(d1.get('statistics', [])):
                total_first_serve_points_scored1 += stat.get('firstServePointsScored', 0)
                total_first_serve_points_total1 += stat.get('firstServePointsTotal', 0)
                total_second_serve_points_scored1 += stat.get('secondServePointsScored', 0)
                total_second_serve_points_total1 += stat.get('secondServePointsTotal', 0)
                total_break_points_scored1 += stat.get('breakPointsScored', 0)
                total_break_points_total1 += stat.get('breakPointsTotal', 0)

            # Calcul des statistiques globales pour le joueur 2
            total_first_serve_points_scored2 = 0
            total_first_serve_points_total2 = 0
            total_second_serve_points_scored2 = 0
            total_second_serve_points_total2 = 0
            total_break_points_scored2 = 0
            total_break_points_total2 = 0

            # Parcourir toutes les surfaces pour le joueur 2
            for i, stat in enumerate(d2.get('statistics', [])):
                total_first_serve_points_scored2 += stat.get('firstServePointsScored', 0)
                total_first_serve_points_total2 += stat.get('firstServePointsTotal', 0)
                total_second_serve_points_scored2 += stat.get('secondServePointsScored', 0)
                total_second_serve_points_total2 += stat.get('secondServePointsTotal', 0)
                total_break_points_scored2 += stat.get('breakPointsScored', 0)
                total_break_points_total2 += stat.get('breakPointsTotal', 0)

            # Calcul des pourcentages de service et retour
            svc1 = float(total_first_serve_points_scored1) / float(
                total_first_serve_points_total1) if total_first_serve_points_total1 > 0 else 0.0
            ret1 = float(total_break_points_scored1) / float(
                total_break_points_total1) if total_break_points_total1 > 0 else 0.0
            svc2 = float(total_first_serve_points_scored2) / float(
                total_first_serve_points_total2) if total_first_serve_points_total2 > 0 else 0.0
            ret2 = float(total_break_points_scored2) / float(
                total_break_points_total2) if total_break_points_total2 > 0 else 0.0

            # Calcul des probabilités
            prob1 = float(svc1) * float(ret1)
            prob2 = float(svc2) * float(ret2)

            # Mise en cache des résultats
            cache[f"player_{playerName1.lower()}_40-40"] = prob1
            cache[f"player_{playerName2.lower()}_40-40"] = prob2
            save_cache(cache)

            result = float(prob1) + float(prob2)
            config.log(f"Résultat final: {result:.4f}")
            print("===== FIN FONCTION get_wta_proba_40A_sofascore =====")
            line += 1
            config.log_clear_line(line)
            return result
        except Exception as e:
            config.log(f"Erreur lors du calcul des statistiques")
            config.log_clear_line(line)
            return 0.0


# Probabilité 40-40 via scraping head-to-head UltimateStatistics

def get_proba_40A_other(playerName1, playerName2, driver1, link=False):
    # Initialise cache en mémoire
    cache = load_cache()
    # Vérifier cache pour chaque joueur
    p1_key = f"player_{unidecode(playerName1).strip().lower().replace('-', ' ')}_40-40"
    p2_key = f"player_{unidecode(playerName2).strip().lower().replace('-', ' ')}_40-40"
    print(p1_key)
    print(p2_key)
    if p1_key in cache and p2_key in cache:
        print('proba found in cache')
        # return cache[p1_key] + cache[p2_key]
    prob_service_joueur1 = 0.0
    prob_service_joueur2 = 0.0
    prob_retour_joueur1 = 0.0
    prob_retour_joueur2 = 0.0
    p1 = unidecode(playerName1).replace('-', ' ').strip()
    p2 = unidecode(playerName2).replace('-', ' ').strip()
    attempt = 0
    total_prob = 0.0

    while attempt < 2:

        print('attempt', attempt)
        try:
            driver1.get('https://www.ultimatetennisstatistics.com/headToHead?tab=statistics')
            WebDriverWait(driver1, 5).until(
                EC.presence_of_element_located((By.ID, 'player1'))
            )
            # Input and player selection with nickname fallback
            fld1 = driver1.find_element(By.ID, 'player1')
            found = False

            # Try with original name first
            fld1.send_keys(playerName1)
            time.sleep(1)
            WebDriverWait(driver1, 5).until(
                EC.visibility_of_element_located((By.ID, 'ui-id-1'))
            )
            for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-1 .ui-menu-item'):
                if p1.lower() in item.text.lower():
                    item.click()
                    found = True
                    break

            # If not found, try with nicknames
            if not found:
                nicknames = get_player_nickname(playerName1)
                if nicknames:
                    for nickname in nicknames:
                        fld1 = WebDriverWait(driver1, 20).until(
                            EC.visibility_of_element_located((By.ID, 'player1'))
                        )
                        fld1.clear()
                        fld1.send_keys(nickname)
                        time.sleep(1)
                        WebDriverWait(driver1, 20).until(
                            EC.visibility_of_element_located((By.ID, 'ui-id-1'))
                        )
                        for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-1 .ui-menu-item'):
                            if nickname.lower() in item.text.lower():
                                print('item.text.lower', item.text.lower)
                                item.click()
                                found = True
                                break
                        if found:
                            break
                        else:
                            for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-1 .ui-menu-item'):
                                item.click()
                                p1_key = 'player1'
                                break
            time.sleep(1)
            fld2 = WebDriverWait(driver1, 5).until(
                EC.visibility_of_element_located((By.ID, 'player2'))
            )
            found = False

            # Try with original name first
            fld2.send_keys(playerName2)
            time.sleep(1)
            WebDriverWait(driver1, 5).until(
                EC.visibility_of_element_located((By.ID, 'ui-id-2'))
            )
            for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-2 .ui-menu-item'):
                if p2.lower() in item.text.lower():
                    print('found', item.text.lower())
                    item.click()
                    found = True
                    break

            # If not found, try with nicknames
            if not found:
                nicknames = get_player_nickname(playerName2)
                if nicknames:
                    for nickname in nicknames:
                        fld2 = WebDriverWait(driver1, 5).until(
                            EC.visibility_of_element_located((By.ID, 'player2'))
                        )
                        print('nickname', nickname)
                        fld2.clear()
                        fld2.send_keys(nickname)
                        WebDriverWait(driver1, 5).until(
                            EC.visibility_of_element_located((By.ID, 'ui-id-2'))
                        )
                        for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-2 .ui-menu-item'):
                            if nickname.lower() in item.text.lower():
                                print('item.text.lower', item.text.lower())
                                item.click()
                                found = True
                                break
                if found:
                    print('found, ', p2_key)
                else:
                    for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-2 .ui-menu-item'):
                        item.click()
                        print('not found, ', p2_key)
                        p2_key = 'player2'
            # Rechargement avec IDs
            m = re.search(r'playerId1=(\d+)&playerId2=(\d+)', driver1.current_url)
            if m:
                driver1.get(
                    f"https://www.ultimatetennisstatistics.com/headToHead?tab=statistics&playerId1={m.group(1)}&playerId2={m.group(2)}"
                )
            WebDriverWait(driver1, 5).until(
                EC.visibility_of_element_located((By.ID, 'statisticsOverview'))
            )
            rows = driver1.find_element(By.ID, 'statisticsOverview').find_elements(By.TAG_NAME, 'tr')
            for tr in rows:
                txt = tr.text.lower()
                if 'service points won %' in txt:
                    a, b = tr.text.split('Service Points Won %')
                    prob_service_joueur1 = float(a.replace('%', '').strip()) / 100 if a else 0.0
                    prob_service_joueur2 = float(b.replace('%', '').strip()) / 100 if b else 0.0
                if 'return points won %' in txt:
                    a, b = tr.text.split('Return Points Won %')
                    prob_retour_joueur1 = float(a.replace('%', '').strip()) / 100 if a else 0.0
                    prob_retour_joueur2 = float(b.replace('%', '').strip()) / 100 if b else 0.0
                    break
            # Calcul et cache individuel
            p1_c = prob_service_joueur1 * prob_retour_joueur1
            p2_c = prob_service_joueur2 * prob_retour_joueur2
            print('p1_key', p1_key)
            print('p2_key', p2_key)
            cache[p1_key] = p1_c
            cache[p2_key] = p2_c
            save_cache(cache)
            total_prob = p1_c + p2_c
            print('Proba 40-40 h2h =', total_prob)
            return total_prob
        except Exception as e:
            print('Erreur get_proba_40A_other :', e)
            attempt += 1
            time.sleep(1)
    if link:
        try:
            driver1.get(link)
        except:
            pass
    p1_key = f"player_{unidecode(playerName1).strip().lower().replace('-', ' ')}_40-40"
    p2_key = f"player_{unidecode(playerName2).strip().lower().replace('-', ' ')}_40-40"
    cache[p1_key] = 0
    cache[p2_key] = 0
    save_cache(cache)
    return total_prob


# Probabilité 40-40 via scraping head-to-head Sofascore

def get_proba_40A_other_sofascore_tofinishdev(playerName1, playerName2, driver1, link=False):
    # Initialise cache en mémoire
    cache = load_cache()
    # Vérifier cache pour chaque joueur
    p1_key = f"player_{unidecode(playerName1).strip().lower().replace('-', ' ')}_40-40"
    p2_key = f"player_{unidecode(playerName2).strip().lower().replace('-', ' ')}_40-40"
    print(p1_key)
    print(p2_key)
    if p1_key in cache and p2_key in cache:
        print('proba found in cache')
        return cache[p1_key] + cache[p2_key]
    prob_service_joueur1 = 0.0
    prob_service_joueur2 = 0.0
    prob_retour_joueur1 = 0.0
    prob_retour_joueur2 = 0.0
    p1 = unidecode(playerName1).replace('-', ' ').strip()
    p2 = unidecode(playerName2).replace('-', ' ').strip()
    attempt = 0
    total_prob = 0.0

    while attempt < 2:

        print('attempt', attempt)
        try:
            driver1.get('https://www.sofascore.com/fr/tennis/team/compare')
            WebDriverWait(driver1, 20).until(
                EC.presence_of_element_located(
                    (By.XPATH, '//*[@id="__next"]/main/div/div/div/div[1]/div[3]/div/div[2]'))
            )
            h2h_block = driver1.find_element(By.XPATH, '//*[@id="__next"]/main/div/div/div/div[1]/div[3]/div/div[2]')
            # Input and player selection with nickname fallback
            flds = h2h_block.find_elements(By.TAG_NAME, 'input')
            fld1 = flds[0]
            found = False

            # Try with original name first
            fld1.send_keys(playerName1)
            time.sleep(2)
            WebDriverWait(driver1, 20).until(
                EC.visibility_of_element_located((By.ID, 'ui-id-1'))
            )
            for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-1 .ui-menu-item'):
                if p1.lower() in item.text.lower():
                    item.click()
                    found = True
                    break

            # If not found, try with nicknames
            if not found:
                nicknames = get_player_nickname(playerName1)
                if nicknames:
                    for nickname in nicknames:
                        fld1 = WebDriverWait(driver1, 20).until(
                            EC.visibility_of_element_located((By.ID, 'player1'))
                        )
                        fld1.clear()
                        fld1.send_keys(nickname)
                        time.sleep(1)
                        WebDriverWait(driver1, 20).until(
                            EC.visibility_of_element_located((By.ID, 'ui-id-1'))
                        )
                        for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-1 .ui-menu-item'):
                            if nickname.lower() in item.text.lower():
                                print('item.text.lower', item.text.lower)
                                item.click()
                                found = True
                                break
                        if found:
                            break
                        else:
                            for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-1 .ui-menu-item'):
                                item.click()
                                p1_key = 'player1'
                                break
            time.sleep(1)
            fld2 = WebDriverWait(driver1, 20).until(
                EC.visibility_of_element_located((By.ID, 'player2'))
            )
            found = False

            # Try with original name first
            fld2.send_keys(playerName2)
            time.sleep(1)
            WebDriverWait(driver1, 20).until(
                EC.visibility_of_element_located((By.ID, 'ui-id-2'))
            )
            for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-2 .ui-menu-item'):
                if p2.lower() in item.text.lower():
                    print('found', item.text.lower())
                    item.click()
                    found = True
                    break

            # If not found, try with nicknames
            if not found:
                nicknames = get_player_nickname(playerName2)
                if nicknames:
                    for nickname in nicknames:
                        fld2 = WebDriverWait(driver1, 20).until(
                            EC.visibility_of_element_located((By.ID, 'player2'))
                        )
                        print('nickname', nickname)
                        fld2.clear()
                        fld2.send_keys(nickname)
                        WebDriverWait(driver1, 20).until(
                            EC.visibility_of_element_located((By.ID, 'ui-id-2'))
                        )
                        for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-2 .ui-menu-item'):
                            if nickname.lower() in item.text.lower():
                                print('item.text.lower', item.text.lower())
                                item.click()
                                found = True
                                break
                if found:
                    print('found, ', p2_key)
                else:
                    for item in driver1.find_elements(By.CSS_SELECTOR, '#ui-id-2 .ui-menu-item'):
                        item.click()
                        print('not found, ', p2_key)
                        p2_key = 'player2'
            # Rechargement avec IDs
            m = re.search(r'playerId1=(\d+)&playerId2=(\d+)', driver1.current_url)
            if m:
                driver1.get(
                    f"https://www.ultimatetennisstatistics.com/headToHead?tab=statistics&playerId1={m.group(1)}&playerId2={m.group(2)}"
                )
            WebDriverWait(driver1, 20).until(
                EC.visibility_of_element_located((By.ID, 'statisticsOverview'))
            )
            rows = driver1.find_element(By.ID, 'statisticsOverview').find_elements(By.TAG_NAME, 'tr')
            for tr in rows:
                txt = tr.text.lower()
                if 'service points won %' in txt:
                    a, b = tr.text.split('Service Points Won %')
                    prob_service_joueur1 = float(a.replace('%', '').strip()) / 100 if a else 0.0
                    prob_service_joueur2 = float(b.replace('%', '').strip()) / 100 if b else 0.0
                if 'return points won %' in txt:
                    a, b = tr.text.split('Return Points Won %')
                    prob_retour_joueur1 = float(a.replace('%', '').strip()) / 100 if a else 0.0
                    prob_retour_joueur2 = float(b.replace('%', '').strip()) / 100 if b else 0.0
                    break
            # Calcul et cache individuel
            p1_c = prob_service_joueur1 * prob_retour_joueur1
            p2_c = prob_service_joueur2 * prob_retour_joueur2
            print('p1_key', p1_key)
            print('p2_key', p2_key)
            cache[p1_key] = p1_c
            cache[p2_key] = p2_c
            save_cache(cache)
            total_prob = p1_c + p2_c
            print('Proba 40-40 h2h =', total_prob)
            return total_prob
        except Exception as e:
            print('Erreur get_proba_40A_other :', e)
            attempt += 1
            time.sleep(1)
    if link:
        try:
            driver1.get(link)
        except:
            pass
    p1_key = f"player_{unidecode(playerName1).strip().lower().replace('-', ' ')}_40-40"
    p2_key = f"player_{unidecode(playerName2).strip().lower().replace('-', ' ')}_40-40"
    cache[p1_key] = 0
    cache[p2_key] = 0
    save_cache(cache)
    return total_prob


# Probabilité 40-40 via scraping WTA Rankings

def get_wta_proba_40A_other(playerName1, playerName2, driver1, link=False):
    # Initialise cache en mémoire
    cache = load_cache()
    """
    Calcule la probabilité d'aller en 40-40 pour deux joueuses WTA via scraping WTA Rankings,
    avec système de cache et gestion des surnoms.
    """
    # Clés de cache individuelles
    p1_key = f"player_{unidecode(playerName1).strip().lower().replace('-', ' ')}_40-40"
    p2_key = f"player_{unidecode(playerName2).strip().lower().replace('-', ' ')}_40-40"

    # Si déjà en cache, on retourne la somme
    if p1_key in cache and p2_key in cache:
        print('Probabilités trouvées en cache')
        return cache[p1_key] + cache[p2_key]

    # Normalisation des noms
    playerName1 = unidecode(playerName1).replace('-', ' ').strip()
    playerName2 = unidecode(playerName2).replace('-', ' ').strip()
    players = [playerName1, playerName2]
    print('get proba other')
    prob_service_joueur1 = 0
    prob_service_joueur2 = 0
    prob_retour_joueur1 = 0
    prob_retour_joueur2 = 0
    prob_40_40_joueur1 = 0
    prob_40_40_joueur2 = 0
    playerName1 = unidecode(playerName1)
    playerName2 = unidecode(playerName2)
    playerName1 = playerName1.replace('-', ' ')
    playerName2 = playerName2.replace('-', ' ')
    tentative = 0
    prob = 0
    ok = 0
    playersName = [playerName1, playerName2]
    while ok == 0 and tentative < 2:
        from ChromeDriver.SetDriver import driver
        i = 1
        try:
            print(playersName)
            for playerName in playersName:
                print(playerName)
                print('try driver get')
                try:
                    driver.switch_to.window(driver.window_handles[0])
                    driver.get('https://www.wtatennis.com/rankings/singles')
                except:
                    print('te')
                print('drvier get done')
                element = WebDriverWait(driver, 5).until(
                    EC.presence_of_element_located(
                        (By.CLASS_NAME, 'rankings__list'))
                )

                fieldplayer1 = driver.find_elements(By.CLASS_NAME, 'js-player-search-button')[0]
                fieldplayer1.click()
                time.sleep(2)
                fieldplayer1 = driver.find_elements(By.CLASS_NAME, 'js-player-search-input')[0]
                fieldplayer1.send_keys(playerName)
                element = WebDriverWait(driver, 5).until(
                    EC.visibility_of_element_located(
                        (By.CLASS_NAME, 'js-rankings-body'))
                )
                time.sleep(5)
                player_block = driver.find_elements(By.CLASS_NAME, 'js-rankings-body')[0]
                player_list = player_block.find_elements(By.CLASS_NAME, 'player-row')
                print('player list length:', len(player_list))

                # If no players found, try with nicknames
                if len(player_list) == 0:
                    nicknames = get_player_nickname(playerName)
                    if nicknames:
                        for nickname in nicknames:
                            fieldplayer1.clear()
                            fieldplayer1.send_keys(nickname)
                            time.sleep(5)
                            player_block = driver.find_elements(By.CLASS_NAME, 'js-rankings-body')[0]
                            player_list = player_block.find_elements(By.CLASS_NAME, 'player-row')
                            if len(player_list) > 0:
                                print('Found player with nickname:', nickname)
                                break

                print('Final player list length:', len(player_list))
                for player in player_list:
                    print('eaach player')
                    player_name = player.find_elements(By.CLASS_NAME, 'player-cell__name-wrap')[0].text.strip().replace(
                        '\n', ' ')
                    print(player_name.lower())
                    if re.search(playerName.lower(), player_name.lower()):
                        print('find')
                        player.click()
                        drawer_links = driver.find_elements(By.CLASS_NAME, 'player-row-drawer__link')
                        for link in drawer_links:
                            if link.is_displayed():
                                print("Lien visible trouvé, on clique.")
                                link.click()

                    else:
                        print('not found')
                    try:
                        time.sleep(2)
                        curretn = driver.current_url + '/stats'
                        print('driver get stats', curretn)
                        driver.switch_to.window(driver.window_handles[0])
                        try:
                            driver.get(curretn)
                        except:
                            print('te')
                        print('driver ok')
                        # Attendre que le conteneur des stats soit chargé
                        WebDriverWait(driver, 5).until(
                            EC.presence_of_element_located((By.CLASS_NAME, "player-stats__secondary-stats"))
                        )
                        print('player-stats__secondary-stats')
                        WebDriverWait(driver, 5).until(
                            EC.presence_of_element_located((By.CLASS_NAME, "tournament-year-dropdown"))
                        )
                        print('tournament-year-dropdown')
                        # Cliquer sur le bouton du menu déroulant
                        dropdown_button = driver.find_element(By.CLASS_NAME, "tournament-year-dropdown__clickzone")
                        dropdown_button.click()

                        # Attendre que les options soient visibles
                        WebDriverWait(driver, 5).until(
                            EC.presence_of_element_located((By.CLASS_NAME, "tournament-year-dropdown__option"))
                        )
                        print('tournament-year-dropdown__option')

                        time.sleep(3)

                        # Sélectionner l'option "2024"
                        option_2025 = driver.find_element(By.XPATH, "//div[@data-value='2025']")
                        option_2025.click()
                        time.sleep(3)
                        # Localiser les stats
                        stats = driver.find_elements(By.CLASS_NAME, "player-stats__secondary")

                        # Parcourir les stats pour récupérer les labels et valeurs
                        print('len stats')
                        print(len(stats))
                        for stat in stats:
                            label = stat.find_element(By.CLASS_NAME, "player-stats__secondary-label").text
                            print('label', label)
                            value = stat.find_element(By.CLASS_NAME, "player-stats__secondary-value").text
                            if label in ["Service Points Won %"]:

                                if i == 2:
                                    prob_service_joueur2 = value.replace('%', '')
                                    print('proba', prob_service_joueur2)

                                    if prob_service_joueur2 == '':
                                        prob_service_joueur2 = 0
                                    else:
                                        prob_service_joueur2 = float(prob_service_joueur2) / 100
                                        print('prob_service_joueur2 : ' + str(prob_service_joueur2))
                                else:
                                    prob_service_joueur1 = value.replace('%', '')
                                    print('proba', prob_service_joueur1)
                                    if prob_service_joueur1 == '':
                                        prob_service_joueur1 = 0
                                    else:
                                        prob_service_joueur1 = float(prob_service_joueur1) / 100
                                        print('prob_service_joueur1 : ' + str(prob_service_joueur1))
                            if label in ["Return Points Won"]:
                                if i == 2:
                                    prob_retour_joueur2 = value.replace('%', '')
                                    if prob_retour_joueur2 == '':
                                        prob_retour_joueur2 = 0
                                    else:
                                        prob_retour_joueur2 = float(prob_retour_joueur2) / 100
                                        print('prob_retour_joueur1 : ' + str(prob_retour_joueur2))
                                else:
                                    prob_retour_joueur1 = value.replace('%', '')
                                    if prob_retour_joueur1 == '':
                                        prob_retour_joueur1 = 0
                                    else:
                                        prob_retour_joueur1 = float(prob_retour_joueur1) / 100
                                        print('prob_retour_joueur1 : ' + str(prob_retour_joueur1))
                        if i == 2:
                            print('break')
                            break
                        else:
                            i = i + 1
                        print('end')
                    except Exception as e:
                        print('no stats found')
                        print(e)
                        if i == 2:
                            print('break')
                            break
                        else:
                            i = i + 1

            # Calculate probabilities for each player
            # Conversion explicite en float pour éviter les erreurs de type
            prob_service_joueur1 = float(prob_service_joueur1) if isinstance(prob_service_joueur1,
                                                                             (int, float)) else 0.0
            prob_retour_joueur1 = float(prob_retour_joueur1) if isinstance(prob_retour_joueur1, (int, float)) else 0.0
            prob_service_joueur2 = float(prob_service_joueur2) if isinstance(prob_service_joueur2,
                                                                             (int, float)) else 0.0
            prob_retour_joueur2 = float(prob_retour_joueur2) if isinstance(prob_retour_joueur2, (int, float)) else 0.0

            prob_40_40_joueur1 = float(prob_service_joueur1) * float(prob_retour_joueur1)
            prob_40_40_joueur2 = float(prob_service_joueur2) * float(prob_retour_joueur2)
            print('Proba j1 40 A = ' + str(prob_40_40_joueur1))
            print('Proba j2 40 A = ' + str(prob_40_40_joueur2))

            # Save individual probabilities to cache
            cache[f"player_{playerName1.lower()}_40-40"] = prob_40_40_joueur1
            cache[f"player_{playerName2.lower()}_40-40"] = prob_40_40_joueur2
            save_cache(cache)

            # Calcul de la probabilité totale
            prob_40_40_totale = float(prob_40_40_joueur1) + float(prob_40_40_joueur2)
            prob = float(prob_40_40_totale)
            print('Proba 40 A = ' + str(prob))
            return prob
        except Exception as e:
            # Initialisation des variables en cas d'erreur
            prob_40_40_joueur1 = 0.0
            prob_40_40_joueur2 = 0.0
            # Save individual probabilities to cache
            cache[f"player_{playerName1.lower()}_40-40"] = prob_40_40_joueur1
            cache[f"player_{playerName2.lower()}_40-40"] = prob_40_40_joueur2
            save_cache(cache)
            print('une erreur est survenue lors de la proba')
            print(e)
            tentative = tentative + 1
            continue
    # Initialisation de la variable prob si elle n'est pas définie
    if 'prob' not in locals():
        prob = 0.0
    # Initialisation de driver s'il n'est pas défini
    if 'driver' not in locals() or driver is None:
        # Importer driver uniquement si nécessaire
        try:
            from ChromeDriver.SetDriver import driver as chrome_driver
            driver = chrome_driver
        except Exception as e:
            print(f"Erreur lors de l'initialisation du driver: {e}")
            driver = None

    # Initialisation de link s'il n'est pas défini
    if 'link' not in locals():
        link = None

    # Vérification que driver et link sont définis avant utilisation
    if link is not None and driver is not None:
        try:
            # Vérifier que driver a les méthodes nécessaires avant de les utiliser
            if hasattr(driver, 'switch_to') and hasattr(driver, 'window_handles') and hasattr(driver, 'get'):
                driver.switch_to.window(driver.window_handles[0])
                driver.get(str(link))
            else:
                print('Driver non initialisé correctement, impossible de naviguer')
        except Exception as e:
            print('Erreur lors de la navigation:', e)
    return prob


def get_player_nickname(name, nickname_file="nicknames.json"):
    """
    Vérifie dans un fichier JSON les surnoms d'un joueur.
    Si `name` est un nom officiel, retourne [nom_officiel] + liste de surnoms.
    Si `name` est un surnom, retourne [nom_officiel] + liste de surnoms.
    Sinon, retourne None.
    """
    try:
        with open(nickname_file, "r", encoding="utf-8") as f:
            mapping = json.load(f)
    except Exception:
        return None
    lower_name = name.strip().lower()
    # Vérifier si c'est un nom officiel
    for real, nicks in mapping.items():
        if real.strip().lower() == lower_name:
            return [real] + nicks
    # Vérifier si c'est un surnom
    for real, nicks in mapping.items():
        for nick in nicks:
            if nick.strip().lower() == lower_name:
                return [real] + nicks
    return None


def get_match_stats_extended(playerName1, playerName2):
    """
    Retourne les stats détaillées des deux joueurs pour décider des scriptTypes.
    Clés : proba40A, svc1, ret1, svc2, ret2 (valeurs 0.0–1.0).
    """
    cache_key = f"match_stats_{unidecode(playerName1).strip().lower()}_{unidecode(playerName2).strip().lower()}"
    cache = load_cache()
    if cache_key in cache:
        return cache[cache_key]

    empty = {'proba40A': 0.0, 'svc1': 0.0, 'ret1': 0.0, 'svc2': 0.0, 'ret2': 0.0}

    def _search_player(name):
        url = f"https://api.auxotracker.fr/api/sports/2/teams/search?search={name.replace(' ', '+')}"
        try:
            resp = requests.get(url, headers=headers, verify=False, timeout=10)
            data = resp.json().get('data', [])
            for p in data:
                if '/' not in p.get('name', ''):
                    return p.get('id')
            return data[0]['id'] if data else None
        except Exception:
            return None

    def _get_player_stats(pid):
        try:
            url = f"https://api.auxotracker.fr/api/stats/tennis/player/{pid}"
            d = requests.get(url, headers=headers, verify=False, timeout=10).json().get('data', {})
            fsps, fspt, bps, bpt = 0, 0, 0, 0
            for stat in d.get('statistics', []):
                fsps += stat.get('firstServePointsScored', 0)
                fspt += stat.get('firstServePointsTotal', 0)
                bps += stat.get('breakPointsScored', 0)
                bpt += stat.get('breakPointsTotal', 0)
            svc = fsps / fspt if fspt > 0 else 0.0
            ret = bps / bpt if bpt > 0 else 0.0
            return svc, ret
        except Exception:
            return 0.0, 0.0

    pid1 = _search_player(playerName1)
    pid2 = _search_player(playerName2)
    if not pid1 and not pid2:
        return empty

    svc1, ret1 = _get_player_stats(pid1) if pid1 else (0.0, 0.0)
    svc2, ret2 = _get_player_stats(pid2) if pid2 else (0.0, 0.0)
    prob1 = svc1 * ret1
    prob2 = svc2 * ret2
    result = {
        'proba40A': prob1 + prob2,
        'svc1': svc1, 'ret1': ret1,
        'svc2': svc2, 'ret2': ret2,
    }
    cache[cache_key] = result
    save_cache(cache)
    return result


# ---------------------------------------------------------------------------
# Sélection des scriptTypes à partir des stats déjà calculées par l'API
# auxotracker (endpoint /tension) — remplace le recalcul svc/ret maison pour
# les scriptTypes qui ont une correspondance directe avec un champ de l'API.
# ---------------------------------------------------------------------------

# Cote de référence 1xBet par marché (seuil de rentabilité en mode strict).
# Seuil de proba brute en mode loose (indépendant de la cote). Pas d'entrée
# HOLD/BREAK ici : seuils pas encore calibrés pour ce mode, retombent sur le
# défaut (1.0, n'active jamais) — sans impact tant que le mode actif reste
# 'in_set' (config.SCRIPT_SELECTION_MODE).
_LOOSE_THRESHOLDS = {
    '15A': 0.40, '30A': 0.25, '40A': 0.20,
    '150': 0.35, '015': 0.35,
    '300': 0.30,
    '400': 0.08, '4015': 0.20, '4030': 0.20,
    '4P': 0.08, '5P': 0.20, '6P': 0.20,
}

# scriptType -> clé correspondante dans probs_in_set/edges de l'API (identité
# sauf pour les alias 4P/5P/6P, qui partagent le champ de 400/4015/4030).
_MATCH_DATA_FIELD = {'4P': '400', '5P': '4015', '6P': '4030'}

# Tous les scriptTypes couverts par l'API auxotracker. HOLD/BREAK ont rejoint
# cette liste le 2026-10-15 : vraie proba (modèle théorique binomial avec
# deuce, basé sur le % de points gagnés au service de chaque joueur) calculée
# côté AuxoTracker, remplace l'ancien proxy local ret_avg/svc_avg (cf.
# ScriptRechercheDeMatch._THRESHOLDS, retiré). 030 a rejoint la liste le même
# jour (d'abord via l'ancien prob_030 théorique par jeu), puis le 2026-11-03
# bascule sur probs_in_set['030_1']/['030_2'] (moyenne des deux joueurs, comme
# 015/150) -- vraie fréquence empirique "mené 0-30 sur son service au moins
# une fois dans les 10 premiers jeux", backfillée depuis l'historique
# point-by-point côté AuxoTracker (cf. CLAUDE.md). Pas de cote de référence
# confirmée pour ce marché -> pas d'edge, seul le mode 'in_set' (seuil >=100%)
# s'applique, comme le reste.
_ALL_SCRIPT_TYPES = ['15A', '30A', '40A', '150', '015', '300', '030', '400', '4015', '4030', '4P', '5P', '6P', 'HOLD', 'BREAK',
                     '3P400', '3P3015', '3P1530', '3P040', 'AT4015', 'AT1540']
# 3P400/3P3015/3P1530/3P040/AT4015/AT1540 ajoutés le 2026-11-14 -- sans ça, le
# classement ne regarde même pas leurs champs probs_in_set (prob_3p_*_in_set/
# prob_reach_*_in_set côté AuxoTracker), donc ils n'apparaissent jamais dans
# script_types peu importe le nombre de matchs traités. Comme pour tout
# scriptType absent de _BACKTESTED_LOWER_THRESHOLD_SCRIPT_TYPES, ils restent au
# seuil 100% par défaut (aucune exception demandée/justifiée pour l'instant) --
# sans risque d'activation prématurée : proba_pct est None tant que
# sample_service_games_3pt/sample_matches_3pt (resp. _4015) du joueur sont trop
# faibles (compteurs qui viennent d'être créés ce jour, cf. CLAUDE.md), et
# `if proba_pct is None: continue` les ignore simplement en attendant.

# Sous ce score de tension du match (0-100), un match est déséquilibré et les
# probas moyennes 15A/30A/40A (in_set) ne sont pas représentatives — même
# seuil que MIN_TIGHTNESS_FOR_SET_LEAD_PROBS côté frontend (TodayMatches.vue)
# et tts.score >= 50 côté MatchController::today (demandé le 2026-10-15).
# 4015/4030 ajoutés le 2026-10-18 à la demande de l'utilisateur (même
# raisonnement que 15A/30A/40A : un match à tightness=0 vu en conditions
# réelles activait quand même 4015/4030 à 100%) -- portée plus large que le
# garde-fou AuxoTracker lui-même, qui ne filtre que 15A/30A/40A côté frontend.
# NB : leurs alias 5P/6P (cf. _MATCH_DATA_FIELD -- même donnée sous-jacente)
# ne sont volontairement PAS dans ce set -- demande explicite de l'utilisateur
# de ne pas étendre au-delà de 4015/4030 (2026-10-18), malgré le fait que 5P/6P
# contournent techniquement ce garde-fou de la même façon. Ne pas les rajouter
# sans redemander.
# 30-0/G:40-0/150/015 restent représentatifs indépendamment de l'équilibre du
# match, donc pas concernés par ce garde-fou.
_MIN_TIGHTNESS_FOR_SET_LEAD_SCRIPT_TYPES = 50
_TIGHTNESS_GATED_SCRIPT_TYPES = {'15A', '30A', '40A', '4015', '4030'}

# Exclusion TOTALE (pas conditionnée à la tension du match, contrairement au
# garde-fou ci-dessus) de 4015/4030/400, demandée le 2026-10-18 -- "pour
# l'instant", donc a priori temporaire. Ne couvre QUE ces 3 codes exacts --
# PAS leurs alias 4P/5P/6P (cf. _MATCH_DATA_FIELD, même donnée sous-jacente :
# 4P->400, 5P->4015, 6P->4030), qui restent donc évaluables normalement tant
# que ce n'est pas explicitement redemandé (cf. feedback_no_unsolicited_
# scope_expansion, l'utilisateur a déjà corrigé une extension non sollicitée
# similaire sur 5P/6P plus tôt le même jour).
# HOLD ajouté le 2026-10-20, même principe (temporaire) -- BREAK n'a PAS été
# demandé, ne pas l'ajouter sans redemander.
_TEMPORARILY_DISABLED_SCRIPT_TYPES = {'4015', '4030', '400', 'HOLD'}

# Durci le 2026-11-03 à la demande de l'utilisateur : 150/300 (reach 15-0 /
# reach 30-0) exigent un échantillon (sample_size) plus large que la normale
# sur un match WTA ou ITF femmes -- mêmes termes de détection que
# prioritize_matches_by_league ci-dessous ('wta', 'féminin', 'femmes',
# 'women'). Seuil choisi par l'utilisateur, pas backtest-validé comme le
# seuil 100%/in_set -- à ajuster s'il se révèle trop/pas assez strict.
_MIN_SAMPLE_SIZE_FOR_WOMEN_150_300 = 500
_WOMEN_SAMPLE_GATED_SCRIPT_TYPES = {'150', '300'}

# Exception au seuil 100%/in_set pour 015/150 (lost_serve), 40A (40a), 30A
# (30a) et 030 (lost_030) -- demandée le 2026-11-14, justifiée par le backtest
# leave-one-out AuxoTracker (cf. commentaire détaillé au point d'usage plus
# bas). 85% = seuil déjà officiellement validé côté AuxoTracker, pas un
# chiffre choisi au hasard. 30a a la meilleure calibration des quatre (39
# matchs verts ≥85%, 97.44% de réussite réelle). 030 est le plus fragile :
# 7 matchs verts seulement (100% de réussite), à réévaluer dès que le volume
# de données AuxoTracker augmente -- support backtest ajouté ce même jour
# (BacktestTennisScores.php côté AuxoTracker), pas encore de recul long terme
# comme les trois autres.
# BREAK ajouté le 2026-11-19 à la demande explicite de l'utilisateur (alléger son
# acceptation) -- même seuil 90%/85% que les autres, bien qu'aucun backtest dédié
# n'existe encore pour ce scriptType précis côté AuxoTracker.
_BACKTESTED_LOWER_THRESHOLD_SCRIPT_TYPES = {'150', '015', '40A', '30A', '030', 'BREAK'}
_BACKTESTED_THRESHOLD_MEN = 90.0

# Demandé explicitement le 2026-11-19 : ces 6 scriptTypes 153040 (ajoutés le 2026-11-14,
# cf. _ALL_SCRIPT_TYPES) ont leur champ probs_in_set présent sous leur propre nom exact
# (vérifié en direct sur l'API : "3P400": null, etc.) mais TOUJOURS null quel que soit le
# match -- les compteurs AuxoTracker sous-jacents viennent d'être créés et n'ont pas
# encore assez d'historique point-by-point. Sans ce repli, `if proba_pct is None:
# continue` les ignore pour TOUS les matchs, 153040 ne s'active donc jamais. Activés ici
# SANS AUCUN FILTRE DE PROBABILITÉ tant que la donnée est absente (pari "à l'aveugle",
# assumé temporairement par l'utilisateur) -- dès qu'AuxoTracker renverra une vraie
# valeur pour un match donné, ce repli ne s'applique plus et le seuil normal (100%, pas
# dans _BACKTESTED_LOWER_THRESHOLD_SCRIPT_TYPES) s'applique comme pour tout le reste.
_NO_DATA_YET_FALLBACK_SCRIPT_TYPES = {'3P400', '3P3015', '3P1530', '3P040', 'AT4015', 'AT1540'}
_BACKTESTED_THRESHOLD_WOMEN = 85.0


def get_match_link_and_probs(playerName1, playerName2, date_str=None):
    """
    Récupère en un seul appel le lien Sofascore ET les probas/edges/tightness
    déjà calculés côté AuxoTracker (table tennis_match_tightness_scores) pour
    CE match précis — remplace l'ancien double appel (lien via
    /matches/tennis/link + stats tension par joueur via /tension, recalculées
    localement). Source unique de vérité, partagée avec le frontend
    AuxoTracker (demandé le 2026-10-15).

    Retourne le dict JSON de l'API (sofascore_link, tightness_score,
    probs_in_set, edges, ...) ou None si le match est introuvable ou l'appel
    a échoué.
    """
    date_str = date_str or datetime.now().strftime("%Y-%m-%d")
    url = "https://api.auxotracker.fr/api/matches/tennis/link"
    params = {"team1": playerName1, "team2": playerName2, "date": date_str}
    # Retentatives sur échec RÉSEAU/PARSING uniquement (timeout, réponse vide —
    # "Expecting value: line 1 column 1" — probable surcharge momentanée sous le
    # volume d'appels séquentiels d'un classement complet, ~100+ matchs en 9min,
    # cf. 16 matchs perdus ainsi lors d'un classement du 2026-10-15, certains
    # visiblement présents et valides côté frontend AuxoTracker juste après).
    # PAS de retry sur un {"success": false} propre : ça, c'est une vraie
    # réponse "match introuvable", pas une panne transitoire.
    last_exc = None
    for attempt in range(3):
        try:
            data = requests.get(url, params=params, timeout=10).json()
            if not data.get('success'):
                config.log(f"[auxotracker] lien+probas introuvables pour {playerName1} vs {playerName2}: {data.get('message')}", 'warning', True)
                return None
            return data
        except Exception as e:
            last_exc = e
            if attempt < 2:
                time.sleep(1 + attempt)
                continue
    config.log(f"[auxotracker] appel lien+probas échoué pour {playerName1} vs {playerName2} (3 tentatives): {last_exc}", 'warning', True)
    return None


def compute_script_types_from_match_data(match_data, mode=None, ligue_name=None):
    """
    Détermine les scriptTypes activables à partir des probas/edges/tightness
    déjà calculés côté AuxoTracker pour CE match (match_data = réponse de
    get_match_link_and_probs) — aucun recalcul local, remplace l'ancienne
    compute_script_types_from_api qui refaisait le calcul à partir de stats
    génériques par joueur via /tension.

    mode: 'strict' (edge > 0, edge déjà calculé côté AuxoTracker vs sa propre
    cote de référence), 'loose' (seuil de proba brute, indépendant de la
    cote), ou 'in_set' (défaut, config.SCRIPT_SELECTION_MODE — seuil ≥100% sur
    le taux "au moins une fois dans les 10 premiers jeux du 1er set" : le
    backtest leave-one-out valide déjà ≥85%, mais l'utilisateur veut rester
    sur les cas sans la moindre exception historique, quitte à activer
    beaucoup moins de scriptTypes).

    15A/30A/40A/4015/4030 sont en plus invalidés si le match n'est pas serré
    (tightness < 50), cf. _TIGHTNESS_GATED_SCRIPT_TYPES ci-dessus.

    ligue_name (optionnel) : libellé de ligue tel que scrapé sur 1xBet (ex:
    "wta. wuhan. dur"), même source que prioritize_matches_by_league
    ci-dessous. Si le match est WTA ou ITF femmes (mêmes termes de détection
    que cette fonction), 150/300 exigent en plus sample_size >=
    _MIN_SAMPLE_SIZE_FOR_WOMEN_150_300 -- demandé le 2026-11-03, l'historique
    disponible sur ces matchs est jugé moins fiable à volume égal.

    Retourne (script_types: list[str], details: dict) — details garde, pour
    chaque scriptType évalué, la proba utilisée (et l'edge en strict).
    """
    mode = mode or getattr(config, 'SCRIPT_SELECTION_MODE', 'strict')
    probs_in_set = match_data.get('probs_in_set') or {}
    edges = match_data.get('edges') or {}
    tightness = match_data.get('tightness_score')
    tightness_gated = tightness is not None and tightness < _MIN_TIGHTNESS_FOR_SET_LEAD_SCRIPT_TYPES
    sample_size = match_data.get('sample_size')
    _ligue_lower = (ligue_name or '').lower()
    is_women_wta_itf = any(term in _ligue_lower for term in ('wta', 'féminin', 'femmes', 'women'))
    women_sample_gated = (
        is_women_wta_itf and
        (sample_size is None or sample_size < _MIN_SAMPLE_SIZE_FOR_WOMEN_150_300)
    )

    def _avg(d, key_base):
        v1, v2 = d.get(f'{key_base}_1'), d.get(f'{key_base}_2')
        if v1 is None or v2 is None:
            return None
        return (float(v1) + float(v2)) / 2

    script_types = []
    details = {}
    for st in _ALL_SCRIPT_TYPES:
        if st in _TEMPORARILY_DISABLED_SCRIPT_TYPES:
            continue
        if tightness_gated and st in _TIGHTNESS_GATED_SCRIPT_TYPES:
            continue
        if women_sample_gated and st in _WOMEN_SAMPLE_GATED_SCRIPT_TYPES:
            continue
        field = _MATCH_DATA_FIELD.get(st, st)
        if st in ('150', '015', '030'):
            proba_pct = _avg(probs_in_set, field)
            edge = _avg(edges, field)
        else:
            raw = probs_in_set.get(field)
            proba_pct = float(raw) if raw is not None else None
            raw_edge = edges.get(field)
            edge = float(raw_edge) if raw_edge is not None else None
        if proba_pct is None:
            if st in _NO_DATA_YET_FALLBACK_SCRIPT_TYPES:
                # cf. commentaire sur _NO_DATA_YET_FALLBACK_SCRIPT_TYPES plus haut --
                # activation sans filtre tant que la donnée AuxoTracker est absente.
                script_types.append(st)
                details[st] = {'proba': None, 'note': 'sans donnée AuxoTracker (fallback temporaire demandé le 2026-11-19)'}
                continue
            # Champ absent (API pas encore à jour pour ce match) — on ignore
            # ce scriptType plutôt que de deviner.
            continue
        proba = proba_pct / 100.0

        if mode == 'strict':
            if edge is None:
                continue
            activable = edge > 0
            details[st] = {'proba': proba, 'edge': edge}
        elif mode == 'in_set':
            # Seuil 100% appliqué sur le pourcentage arrondi à l'entier (et non
            # la valeur brute) : le panneau AuxoTracker affiche lui-même
            # proba_pct arrondi, donc 99.5%-100.49% s'affichent déjà "100% ✅"
            # côté utilisateur -- comparer sur la valeur brute non-arrondie
            # excluait silencieusement des scriptTypes que l'utilisateur voit
            # comme "à 100%" (ex: 4015 à 99.96%, 4030 à 99.75% sur un vrai
            # match le 2026-10-18, tous deux arrondis à 100% dans le panneau).
            #
            # Exception ciblée 015/150/40A/30A (demandée le 2026-11-14, backtest
            # leave-one-out AuxoTracker à l'appui -- 015/150 = champ
            # 'lost_serve' : 88.73% de réussite réelle sur les matchs "verts"
            # ≥85%, 74% sur les value bets ; 40A = champ '40a' direct : 97.22%
            # de réussite réelle sur les verts ≥85%, 100% sur 3 value bets ;
            # 30A = champ '30a' direct : 97.44% de réussite réelle sur 39
            # matchs verts ≥85%, 100% sur 3 value bets) :
            # la proba moyenne prédite pour ces marchés plafonne structurellement
            # bien en dessous de 100% (ex: 89.04% en moyenne pour lost_serve),
            # donc le seuil 100% les exclut presque systématiquement quelle que
            # soit la qualité réelle du modèle. Seuil dédié 90% (hommes) / 85%
            # (WTA/ITF/world tennis femmes -- même détection is_women_wta_itf,
            # 85% choisi car c'est le seuil déjà officiellement validé côté
            # AuxoTracker). Les autres scriptTypes gardent 100% sans exception --
            # rien n'indique qu'ils ont le même plafond structurel. 030 n'a que
            # 7 matchs verts de backtest pour l'instant, et BREAK (ajouté le
            # 2026-11-19 à la demande explicite de l'utilisateur) aucun backtest
            # dédié du tout -- à réévaluer dès que le volume de données
            # AuxoTracker augmente pour ces deux-là.
            if st in _BACKTESTED_LOWER_THRESHOLD_SCRIPT_TYPES:
                threshold_pct = _BACKTESTED_THRESHOLD_WOMEN if is_women_wta_itf else _BACKTESTED_THRESHOLD_MEN
                activable = round(proba_pct) >= threshold_pct
                details[st] = {'proba': proba, 'threshold': threshold_pct / 100.0}
            else:
                activable = round(proba_pct) >= 100
                details[st] = {'proba': proba, 'threshold': 1.0}
        else:
            threshold = _LOOSE_THRESHOLDS.get(st, 1.0)
            activable = proba >= threshold
            details[st] = {'proba': proba, 'threshold': threshold}

        if activable:
            script_types.append(st)

    # 15V1/15V2 : logique dédiée, pas le seuil proba/edge classique ci-dessus.
    # 15V1 cible le FAVORI du match (classement ATP/WTA le plus bas), 15V2 le
    # non-favori — chacun un process Chrome séparé (VALID_SCRIPTTYPES_15V1/15V2
    # dans config.py garantit que l'un n'hérite jamais du scriptType de l'autre).
    # Chacun n'est activé QUE si SON propre risque de perdre tout son jeu de
    # service à zéro (SERVERLOSS, prob_server_loss1/2 côté AuxoTracker) reste
    # sous un seuil "acceptable" (demandé le 2026-10-28 — "si leurs stats le
    # permettent"). Pas de cote de référence pour ce marché -> pas d'edge, mode
    # strict/in_set/loose ne s'applique pas ici. (Le passage à un ajout
    # systématique du 2026-11-09 a été retiré le même jour — retour à ce
    # filtre d'origine.)
    # Seuil durci pour WTA/ITF femmes/"world tennis" femmes (demandé le
    # 2026-11-14) : même détection is_women_wta_itf que le garde-fou 150/300
    # plus haut ('wta', 'féminin', 'femmes', 'women' dans le nom de ligue) --
    # couvre aussi bien un "wta. xxx" qu'un "world tennis. xxx. women", mais
    # pas un "world tennis" masculin. Seuil nettement plus bas (2% au lieu de
    # 5%) : à ajuster si trop/pas assez strict.
    _SERVER_LOSS_SAFE_THRESHOLD = 3.0 if is_women_wta_itf else 5.0  # %, sous ce seuil = "les stats le permettent"
    ranking1 = (match_data.get('team1') or {}).get('ranking')
    ranking2 = (match_data.get('team2') or {}).get('ranking')
    server_loss1 = probs_in_set.get('SERVERLOSS_1')
    server_loss2 = probs_in_set.get('SERVERLOSS_2')
    if (ranking1 is not None and ranking2 is not None and float(ranking1) != float(ranking2)
            and server_loss1 is not None and server_loss2 is not None):
        favori_is_1 = float(ranking1) < float(ranking2)
        favori_loss = float(server_loss1) if favori_is_1 else float(server_loss2)
        underdog_loss = float(server_loss2) if favori_is_1 else float(server_loss1)
        if favori_loss < _SERVER_LOSS_SAFE_THRESHOLD:
            script_types.append('15V1')
            details['15V1'] = {
                'favori_ranking': ranking1 if favori_is_1 else ranking2,
                'server_loss': favori_loss, 'threshold': _SERVER_LOSS_SAFE_THRESHOLD,
            }
        if underdog_loss < _SERVER_LOSS_SAFE_THRESHOLD:
            script_types.append('15V2')
            details['15V2'] = {
                'underdog_ranking': ranking2 if favori_is_1 else ranking1,
                'server_loss': underdog_loss, 'threshold': _SERVER_LOSS_SAFE_THRESHOLD,
            }

    return script_types, details
