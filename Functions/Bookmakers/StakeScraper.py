# -*- coding: utf-8 -*-
"""
Scraper Selenium pour Stake.bet — fenêtre 11 du driver partagé (port 43151).
VPN requis (Toronto / Canada).
DOM standard (pas de shadow root).
"""
import os
import json
import time
import random
from typing import Optional, List, Dict

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from Functions.BetLabelsDB import get_label
from Functions.Logs.Logger import log
from Functions.Logs import BetTrace


# ── Résolution IA des labels Stake ──────────────────────────────────────────

def _get_anthropic_client():
    """Retourne le client IA : Claude Code (USE_CLAUDE_CODE=1), IA locale (USE_IA_LOCALE=1), sinon API Anthropic."""
    try:
        from Functions.claude_code_client import ClientClaudeCode, claude_code_actif
        if claude_code_actif():
            return ClientClaudeCode()
        from Functions.ia_locale import ClientIALocale, ia_locale_active
        if ia_locale_active():
            return ClientIALocale()
        import anthropic
        api_key = os.getenv("ANTHROPIC_API_KEY") or os.getenv("CLAUDE_API_KEY", "")
        if not api_key:
            return None
        return anthropic.Anthropic(api_key=api_key)
    except Exception:
        return None


def _ai_resolve_match(candidates: List[Dict], equipe_1: str, equipe_2: str) -> "tuple[Optional[str], Optional[str]]":
    """
    Demande à Claude de choisir le bon match parmi les résultats de recherche.
    candidates = [{"text": "Panama\nAngleterre", "url": "https://..."}]
    Retourne (url, texte_candidat) ou (None, None).
    """
    client = _get_anthropic_client()
    if not client or not candidates:
        return None, None
    try:
        lines = "\n".join(
            f"{i+1}. [{c['text'].strip()[:60]}] → {c['url']}"
            for i, c in enumerate(candidates)
        )
        prompt = (
            f"Je cherche le match de sport entre '{equipe_1}' et '{equipe_2}'.\n"
            f"Voici les résultats trouvés sur Stake.bet :\n{lines}\n\n"
            f"Quel numéro correspond au bon match ? "
            f"Réponds uniquement avec le numéro (ex: 1) ou 'aucun' si rien ne correspond."
        )
        resp = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=10,
            messages=[{"role": "user", "content": prompt}]
        )
        answer = resp.content[0].text.strip().lower()
        if answer.isdigit():
            idx = int(answer) - 1
            if 0 <= idx < len(candidates):
                log(f"[Stake AI] ✅ Match résolu: {candidates[idx]['text'].strip()[:50]}", "info")
                return candidates[idx]["url"], candidates[idx]["text"]
    except Exception as e:
        log(f"[Stake AI] Erreur résolution match: {e}", "warning")
    return None, None


def _ai_resolve_outcome(available_outcomes: List[str], event: Dict) -> Optional[str]:
    """
    Demande à Claude de choisir le bon bouton parmi les outcomes disponibles.
    available_outcomes = ["Angleterre\n1,15", "Kane, Harry\n1,49", ...]
    event = {"intitule": "Buteur Harry Kane", "selection": "Harry Kane", "type_de_pari": "..."}
    Retourne le label (première ligne du texte bouton) du bon outcome, ou None.
    """
    client = _get_anthropic_client()
    if not client or not available_outcomes:
        return None
    try:
        labels = [o.split("\n")[0].strip() for o in available_outcomes]
        lines  = "\n".join(f"{i+1}. {l}" for i, l in enumerate(labels))
        equipe_ctx = ""
        if event.get("equipe_1") and event.get("equipe_2"):
            e1, e2 = event["equipe_1"], event["equipe_2"]
            equipe_ctx = (
                f"Match : {e1} (équipe 1 / domicile) vs {e2} (équipe 2 / extérieur).\n"
                f"Double Chance : 1X = {e1} gagne OU nul | X2 = nul OU {e2} gagne | 12 = {e1} OU {e2} gagne (pas de nul).\n"
            )
        betting_glossary = (
            "=== GLOSSAIRE PARIS SPORTIFS (1XBET / Stake) ===\n"
            "\n"
            "RÉSULTAT (1x2):\n"
            "  V1 / 1 / W1 / Home Win / Victoire 1 / Équipe 1 gagne = victoire domicile\n"
            "  X / N / Draw / Nul / Match Nul = match nul\n"
            "  V2 / 2 / W2 / Away Win / Victoire 2 / Équipe 2 gagne = victoire extérieur\n"
            "\n"
            "DOUBLE CHANCE (Double chance):\n"
            "  1X / DC 1X = domicile OU nul\n"
            "  X2 / 2X / DC X2 = nul OU extérieur — NE PAS confondre avec V2 seul !\n"
            "  12 / DC 12 = domicile OU extérieur (pas de nul)\n"
            "\n"
            "TOTAUX BUTS (Total / Over-Under):\n"
            "  'Total Plus de N' = Over N = O N = +N = plus de N buts au total\n"
            "  'Total Moins de N' = Under N = U N = -N = moins de N buts au total\n"
            "  'Total Individuel 1 Plus de N' = plus de N buts par l'équipe 1\n"
            "  'Total Individuel 2 Plus de N' = plus de N buts par l'équipe 2\n"
            "  Exemples : Total Plus de 0.5 / 1.5 / 2.5 / 3.5 / 4.5 / 5 ...\n"
            "\n"
            "BOTH TEAMS TO SCORE (Les deux équipes vont marquer):\n"
            "  BTTS Oui / Les deux équipes vont marquer - Oui / Both Score Yes = les 2 marquent\n"
            "  BTTS Non / Les deux équipes vont marquer - Non / Both Score No = au moins 1 ne marque pas\n"
            "  'Chaque Equipe va marquer 2 Ou Plus - Oui' = les 2 marquent ≥2 buts\n"
            "\n"
            "HANDICAP EUROPÉEN (Handicap):\n"
            "  'Handicap 1 (+N)' = équipe 1 avec +N buts d'avantage\n"
            "  'Handicap 1 (-N)' = équipe 1 doit gagner par plus de N buts\n"
            "  'Handiсap 2 (+N)' = équipe 2 avec +N buts d'avantage\n"
            "  'Handiсap 2 (-N)' = équipe 2 doit gagner par plus de N buts\n"
            "\n"
            "HANDICAP ASIATIQUE (Handicap asiatique):\n"
            "  'Handicap 1 (0)' / AH 0 / Draw No Bet / DNB / Remboursé si nul = remboursé si nul\n"
            "  'Handicap 1 (-0.5)' = équipe 1 doit gagner (pas de nul)\n"
            "  'Handicap 1 (+0.5)' = équipe 1 gagne si victoire OU nul\n"
            "  'Handicap 1 (-0.25)' / (-0.75) / (-1.25) = quart de handicap asiatique\n"
            "\n"
            "TOTAL ASIATIQUE (Total Asiatique):\n"
            "  Fonctionne comme Over/Under mais avec remboursement partiel sur la ligne exacte\n"
            "\n"
            "PROCHAIN BUT (Prochain But):\n"
            "  'Equipe 1 va marquer le prochain But N' = équipe 1 marque le Nème but\n"
            "  'Equipe 2 va marquer le prochain But N' = équipe 2 marque le Nème but\n"
            "  'Aucune Equipe ne va marquer le prochain But N' = pas de Nème but\n"
            "\n"
            "SCORE EXACT (Score exact):\n"
            "  'Score exact 0-0', '1-0', '0-1', '1-1', '2-0', '2-1', '0-2' etc.\n"
            "\n"
            "PAIR/IMPAIR (Pair/Impair):\n"
            "  Pair / Even = nombre de buts pair (0, 2, 4...)\n"
            "  Impair / Odd = nombre de buts impair (1, 3, 5...)\n"
            "\n"
            "MI-TEMPS:\n"
            "  1ère mi-temps = 1MT = HT = résultat/total de la 1ère mi-temps\n"
            "  2ème mi-temps = 2MT = résultat/total de la 2ème mi-temps\n"
            "  Mi-Temps/Final / MT-Fin = combiné résultat MT + résultat final\n"
            "\n"
            "BUTEURS (Statistiques des joueurs):\n"
            "  '[Joueur] va marquer un but à tout moment - Oui' = buteur anytime\n"
            "  '[Joueur] va marquer un but, remplacements compris - Oui' = buteur remplaçant inclus\n"
            "  'Va marquer le premier But [Joueur]' = premier buteur\n"
            "  'Va marquer le dernier But [Joueur]' = dernier buteur\n"
            "  '[Joueur] Va marquer Plus de (1.5)' = marque 2 buts ou plus\n"
            "  Noms inversés sur Stake : 'Harry Kane' → 'Kane, Harry'\n"
            "\n"
            "CORNERS (Corners):\n"
            "  'Total Plus/Moins de N. Corners' = total corners\n"
            "  'Handicap asiatique. Corners' = handicap sur les corners\n"
            "\n"
            "TENNIS (labels Stake réels) :\n"
            "  Vainqueur match : bouton = nom du joueur ex. 'Vukic, Aleksandar' ou 'Brooksby, Jenson'\n"
            "  '1st set - vainqueur' / '2nd set - vainqueur' : bouton = nom du joueur\n"
            "  'Set handicap' : boutons '1.5' / '-1.5' (positif = joueur 1, négatif = joueur 2)\n"
            "  'Jeux handicap' : boutons '3.5'/'-3.5', '4.5'/'-4.5', '5.5'/'-5.5'\n"
            "  'Total jeux' : 'Plus de 37.5' / 'Moins de 37.5' (ou 38.5, 39.5...)\n"
            "  '1st set - total jeux' : 'Plus de 8.5' / 'Moins de 8.5' (ou 9.5, 10.5...)\n"
            "  'Total sets' : 'Plus de 3.5' / 'Moins de 3.5' / 'Plus de 4.5' / 'Moins de 4.5'\n"
            "  'Nombre exact de sets' : bouton '3' / '4' / '5'\n"
            "  '[Joueur] total jeux' : 'Plus de 18.5' / 'Moins de 18.5'\n"
            "  '[Joueur] remporte un set' : 'oui' / 'non'\n"
            "  '[Joueur] gagnera exactement 1 set' / '2 sets' : 'oui' / 'non'\n"
            "  'Vainqueur et total' : 'Joueur & plus de 38.5' / 'Joueur & moins de 38.5'\n"
            "  'Résulat double (1er set/match)' : ex. 'VUK/VUK' = gagne 1er set ET match\n"
            "  Scores en sets 1XBET → Stake : 'Victoire en Sets 2-0' / '2-1' = 'Score correct' 2-0 ou 2-1\n"
            "  Aces / Breaks : 'Total Plus/Moins de N. Aces' / 'Total Plus/Moins de N. Breaks'\n"
            "\n"
            "BASKETBALL (labels Stake réels) :\n"
            "  'Vainqueur (prolongations incluses)' : bouton = nom de l'équipe\n"
            "  'Handicap (prolongations incluses)' : '-5'/'+5', '-5.5'/'+5.5' etc.\n"
            "  'Total (prolongations incluses)' : 'Plus de 179.5' / 'Moins de 179.5'\n"
            "  '[Equipe] total (prolongations incluses)' : 'Plus de 93.5' / 'Moins de 93.5'\n"
            "  'Mi-temps/Fin de match' : 'IND/IND', 'IND/LAS' etc. (abréviations)\n"
            "  'Marge de victoire (inclus prolongations)' : 'par 1-5' / 'par 6-10' / 'par 11 ou +'\n"
            "  'Y aura-t-il des prolongations ?' : 'oui' / 'non'\n"
            "  'Points du joueur (incluent la prolongation)' : '[Joueur] 10+' / '12+' / '14+' etc.\n"
            "  'Rebonds du joueur (incl. prolongations)' : 'Plus de 9.5' / 'Moins de 9.5'\n"
            "  Double-Double / Triple-Double = stats combinées joueur\n"
            "\n"
            "================================================\n"
        )
        prompt = (
            f"{betting_glossary}"
            f"{equipe_ctx}"
            f"Je veux parier sur : '{event.get('intitule', '')}' "
            f"(sélection: '{event.get('selection', '')}', "
            f"type: '{event.get('type_de_pari', '')}').\n\n"
            f"Voici les boutons disponibles sur Stake.bet :\n{lines}\n\n"
            f"Quel numéro correspond à ma sélection ? "
            f"Réponds uniquement avec le numéro (ex: 3) ou 'aucun' si rien ne correspond."
        )
        resp = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=10,
            messages=[{"role": "user", "content": prompt}]
        )
        answer = resp.content[0].text.strip().lower()
        if answer.isdigit():
            idx = int(answer) - 1
            if 0 <= idx < len(labels):
                log(f"[Stake AI] ✅ Outcome résolu: '{labels[idx]}'", "info")
                return labels[idx]
    except Exception as e:
        log(f"[Stake AI] Erreur résolution outcome: {e}", "warning")
    return None

STAKE_URL    = "https://stake.bet"
LOGIN_URL    = "https://stake.bet/?modal=login"
STAKE_WINDOW = 11

SPORTS_MAP = {
    "1": "soccer",
    "2": "tennis",
    "3": "soccer",
    "4": "basketball",
    "5": "rugby",
    "6": "american-football",
    "7": "baseball",
    "8": "handball",
    "9": "ice-hockey",
    "10": "table-tennis",
    "11": "volleyball",
    "12": "boxing",
    "13": "mma",
    "14": "cricket",
    "15": "golf",
    "16": "formula-1",
    "17": "cycling",
    "18": "darts",
    "19": "snooker",
    "20": "futsal",
    "21": "padel",
    "22": "badminton",
    "23": "waterpolo",
    "24": "rugby",
}

SEL_SESSION = [
    "[class*='userBalance']", "[class*='user-balance']",
    "[data-test='balance']", "[class*='HeaderUser']",
    "[class*='walletBalance']", "[class*='wallet-balance']",
    "button[class*='wallet']",
]


def _human_wait(a: float = 0.8, b: float = 1.5):
    import random
    time.sleep(a + random.random() * (b - a))


_CDP_STEALTH = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
Object.defineProperty(navigator, 'languages', {get: () => ['fr-FR','fr','en-US']});
if (!window.chrome) window.chrome = {runtime: {}, loadTimes: function(){}, csi: function(){}, app: {}};
"""


def _clear_type(driver, element, text: str):
    element.click(); time.sleep(0.2)
    try: element.clear()
    except Exception: pass
    driver.execute_script("arguments[0].value='';", element)
    time.sleep(0.15)
    for char in text:
        element.send_keys(char)
        time.sleep(random.uniform(0.07, 0.17))


class StakeScraper:
    name = "Stake"
    requires_vpn = False

    def _get_driver(self):
        import config
        from ChromeDriver.SetDriver import get_script_driver
        return get_script_driver(STAKE_WINDOW)

    # ── Session ──────────────────────────────────────────────────────────

    def is_logged_in(self, driver) -> bool:
        try:
            driver.get(STAKE_URL)
            _human_wait(2.5, 3.5)
            for sel in SEL_SESSION:
                try:
                    els = driver.find_elements(By.CSS_SELECTOR, sel)
                    for el in els:
                        try:
                            if el.text.strip():
                                log(f"[Stake] Session active ({sel})", "info")
                                return True
                        except Exception:
                            continue
                except Exception:
                    continue
            # Si le bouton "Se Connecter" est absent, probablement connecté
            try:
                btns = driver.find_elements(By.CSS_SELECTOR, "button")
                btn_texts = []
                for b in btns:
                    try:
                        btn_texts.append(b.text.strip().lower())
                    except Exception:
                        continue
                if not any("connecter" in t for t in btn_texts):
                    log("[Stake] Session active (bouton connexion absent)", "info")
                    return True
            except Exception:
                pass
            return False
        except Exception as e:
            log(f"[Stake] Erreur is_logged_in: {e}", "error")
            return False

    # ── Login automatique ────────────────────────────────────────────────

    def login(self, driver) -> bool:
        """Connexion automatique Stake via modal (3 retries)."""
        email    = os.getenv("STAKE_EMAIL", "")
        password = os.getenv("STAKE_PASSWORD", "")
        if not email or not password:
            log("[Stake] Credentials manquants (STAKE_EMAIL / STAKE_PASSWORD)", "error")
            return False

        driver.set_window_size(1280, 900)
        try:
            driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument",
                                   {"source": _CDP_STEALTH})
        except Exception:
            pass

        for attempt in range(1, 4):
            log(f"[Stake] Tentative {attempt}/3...", "info")
            try:
                if self._attempt_login(driver, email, password):
                    return True
            except Exception as e:
                log(f"[Stake] Erreur tentative {attempt}: {e}", "error")
            if attempt < 3:
                log("[Stake] Rechargement avant retry...", "info")
                driver.get(STAKE_URL)
                _human_wait(3.0, 4.0)

        log("[Stake] Echec apres 3 tentatives", "error")
        return False

    def _attempt_login(self, driver, email: str, password: str) -> bool:
        driver.get(STAKE_URL)
        _human_wait(3.0, 4.5)

        # Clic bouton "Se Connecter"
        se_connecter = None
        for btn in driver.find_elements(By.CSS_SELECTOR, "button"):
            if "connecter" in (btn.text or "").lower():
                se_connecter = btn
                break
        if not se_connecter:
            log("[Stake] Bouton connexion introuvable", "error")
            return False

        driver.execute_script("arguments[0].click();", se_connecter)
        _human_wait(2.0, 3.0)

        # Champs du modal
        email_inp = driver.find_elements(By.CSS_SELECTOR,
            "input[autocomplete*='username'], input[type='email'], input[type='text']")
        pwd_inp   = driver.find_elements(By.CSS_SELECTOR, "input[type='password']")

        if not email_inp or not pwd_inp:
            log("[Stake] Champs login/password introuvables", "error")
            return False

        _clear_type(driver, email_inp[0], email)
        _human_wait(0.4, 0.8)
        _clear_type(driver, pwd_inp[0], password)
        _human_wait(0.4, 0.8)

        # Submit
        submit = None
        for btn in driver.find_elements(By.CSS_SELECTOR, "button[type='submit'], button"):
            t = btn.text.strip().lower()
            if any(w in t for w in ["connecter", "login", "sign in", "connexion"]):
                submit = btn
                break
        if submit:
            driver.execute_script("arguments[0].click();", submit)
        else:
            pwd_inp[0].send_keys(Keys.RETURN)

        _human_wait(5.0, 7.0)

        # Verif session
        for sel in SEL_SESSION:
            for el in driver.find_elements(By.CSS_SELECTOR, sel):
                if el.text.strip():
                    log("[Stake] Connexion reussie", "info")
                    return True
        # Bouton connexion toujours present ?
        btns = [b.text.strip().lower() for b in driver.find_elements(By.CSS_SELECTOR, "button")]
        if not any("connecter" in t for t in btns):
            log("[Stake] Connexion reussie (bouton absent)", "info")
            return True

        log("[Stake] Echec connexion", "error")
        return False

    # ── Recherche de match ───────────────────────────────────────────────

    def search_match(self, driver, equipe_1: str, equipe_2: str, sport: str, date: str) -> Optional[str]:
        """
        Cherche un match via la barre de recherche globale de Stake.bet.
        Flux validé par inspection DOM :
          1. Clic sur l'icône loupe (header)
          2. Saisie du nom d'une équipe dans input[placeholder='Rechercher sur Stake.com']
          3. Clic sur le lien match dans les résultats (a.absolute.inset-0 ou a[href*='/sports/'])
        """
        try:
            # ── 0. Naviguer vers la page sport pour filtrer les résultats ──
            sport_slug = SPORTS_MAP.get(str(sport), "soccer")
            sport_url = f"{STAKE_URL}/fr/sports/{sport_slug}"
            log(f"[Stake] Navigation sport: {sport_url}", "info")
            driver.get(sport_url)
            _human_wait(4.0, 5.0)

            e1, e2 = equipe_1.lower(), equipe_2.lower()

            # ── 1. Ouvrir la barre de recherche ───────────────────────────
            # Sélecteurs de l'input de recherche (priorité ordre)
            SEARCH_INPUT_SELS = [
                'input.game-search__input',
                '[class*="game-search__input"]',
                'input[placeholder*="Rechercher sur Stake"]',
                'input[placeholder*="Search"]',
            ]

            def _find_search_input():
                for sel in SEARCH_INPUT_SELS:
                    els = driver.find_elements(By.CSS_SELECTOR, sel)
                    if els:
                        return els[0]
                return None

            # Vérifier si l'input est déjà visible
            _human_wait(1.0, 1.5)
            search_input = _find_search_input()

            # Si pas visible, essayer de cliquer le bouton loupe
            if not search_input:
                # Essai 1 : data-testid / class search
                for sel in ['[data-testid="top-search"]', 'button[data-testid*="search"]',
                            '[class*="search-icon"]', '[class*="game-search"]']:
                    btns = driver.find_elements(By.CSS_SELECTOR, sel)
                    for btn in btns:
                        try:
                            driver.execute_script(
                                "arguments[0].dispatchEvent(new MouseEvent('click', {bubbles:true}))", btn)
                            _human_wait(0.8, 1.2)
                            search_input = _find_search_input()
                            if search_input:
                                break
                        except Exception:
                            continue
                    if search_input:
                        break

            # Essai 1bis : bouton loupe par aria-label (refonte UI Stake constatée le
            # 2026-10-28 -- les sélecteurs data-testid/class ci-dessus ne matchent plus
            # rien, le bouton réel n'a qu'un aria-label "Rechercher"/"Search", ignoré par
            # le fallback générique ci-dessous qui exclut tout bouton avec aria-label).
            if not search_input:
                clicked = driver.execute_script("""
                    var btns = Array.from(document.querySelectorAll('button[aria-label]'));
                    var btn = btns.find(function(b) {
                        var a = (b.getAttribute('aria-label') || '').toLowerCase();
                        return a.indexOf('recherch') !== -1 || a.indexOf('search') !== -1;
                    });
                    if (btn) { btn.dispatchEvent(new MouseEvent('click', {bubbles:true})); return true; }
                    return false;
                """)
                if clicked:
                    _human_wait(0.8, 1.2)
                    search_input = _find_search_input()

            # Essai 2 : cliquer bouton anonyme dans SECTION (ancienne méthode)
            if not search_input:
                driver.execute_script("""
                    var SKIP_TESTID = new Set(['coin-toggle','wallet','user-dropdown-toggle','left-sidebar-close']);
                    var SKIP_ARIA  = new Set(['Toggle Notifications Widget','Open Dropdown','Toggle Sidebar']);
                    var all = Array.from(document.querySelectorAll('button'));
                    for (var b of all) {
                        var r = b.getBoundingClientRect();
                        if (r.x <= 0 || r.y < 0 || r.y > 80 || r.width <= 0) continue;
                        var tid = b.getAttribute('data-testid') || '';
                        var aria = b.getAttribute('aria-label') || '';
                        if (SKIP_TESTID.has(tid) || SKIP_ARIA.has(aria)) continue;
                        if (tid || aria) continue;
                        var p = b.parentElement;
                        while (p) {
                            if (p.tagName === 'SECTION') { b.click(); return true; }
                            p = p.parentElement;
                        }
                    }
                    return false;
                """)
                _human_wait(0.8, 1.2)
                search_input = _find_search_input()

            if not search_input:
                log("[Stake] ❌ Barre de recherche non trouvée", "error")
                return None

            log("[Stake] ✅ Barre de recherche trouvée", "info")

            def _type_and_collect(query):
                driver.execute_script("""
                    arguments[0].focus();
                    arguments[0].value = arguments[1];
                    arguments[0].dispatchEvent(new Event('input', {bubbles: true}));
                    arguments[0].dispatchEvent(new KeyboardEvent('keydown', {bubbles: true, key: 'a'}));
                """, search_input, query)
                _human_wait(2.0, 2.5)

                # Cliquer sur "Paris Sportifs" si présent
                for btn in driver.find_elements(By.CSS_SELECTOR, "button"):
                    if "paris sportifs" in (btn.text or "").lower():
                        driver.execute_script(
                            "arguments[0].dispatchEvent(new MouseEvent('click', {bubbles:true}))", btn)
                        _human_wait(0.5, 1.0)
                        break

                found = []
                seen = set()
                for link in driver.find_elements(By.CSS_SELECTOR, "a[href*='/sports/']"):
                    try:
                        if not link.is_displayed():
                            continue
                        href = (link.get_attribute("href") or "").split("?")[0]
                        text = (link.text or "").strip()
                        if not href or href in seen:
                            continue
                        parts = href.rstrip("/").split("/")
                        if len(parts) < 7:  # URL de match = au moins 7 segments
                            continue
                        seen.add(href)
                        found.append({"text": text, "url": href})
                    except Exception:
                        continue
                return found

            candidates = _type_and_collect(equipe_1)

            # Repli : noms tennis "Nom Prénom" (ex: "Humbert Ugo") parfois sans résultat
            # via saisie synthétique -- le premier mot seul (surnom) fonctionne de façon
            # fiable (constaté le 2026-10-28, cf. stake.js searchMatch).
            if not candidates:
                first_word = (equipe_1 or "").strip().split(" ")[0]
                if first_word and first_word != equipe_1:
                    candidates = _type_and_collect(first_word)

            if not candidates:
                log(f"[Stake] Aucun candidat match trouvé pour: {equipe_1} vs {equipe_2}", "warning")
                return None

            # ── 5. Match exact d'abord (rapide, sans appel API) ───────────
            for c in candidates:
                t = c["text"].lower()
                href_lower = c["url"].lower()
                e1_slug = e1.replace(" ", "-")
                e2_slug = e2.replace(" ", "-")
                if (e1 in t and e2 in t) or (e1_slug in href_lower and e2_slug in href_lower):
                    log(f"[Stake] ✅ Match exact: {c['text'][:60]}", "info")
                    return c["url"]

            # ── 6. Résolution IA si pas de match exact ────────────────────
            log(f"[Stake] Résolution IA pour: {equipe_1} vs {equipe_2} ({len(candidates)} candidats)", "info")
            url, _resolved_text = _ai_resolve_match(candidates, equipe_1, equipe_2)
            if url:
                return url

            log(f"[Stake] Match non trouvé: {equipe_1} vs {equipe_2}", "warning")
            return None
        except Exception as e:
            log(f"[Stake] Erreur search_match: {e}", "error")
            return None

    # ── Cotes ────────────────────────────────────────────────────────────

    def _find_dnb_outcome(self, driver, team_idx: int) -> Optional[float]:
        """Cherche la cote Draw No Bet (Remboursé si match nul) pour team_idx (1 ou 2)."""
        import re as _re
        result = driver.execute_script("""
            var spans = Array.from(document.querySelectorAll('span'));
            var dnbSpan = spans.find(s => s.textContent.trim().toLowerCase().includes('remboursé si match nul')
                                       || s.textContent.trim().toLowerCase().includes('draw no bet'));
            if (!dnbSpan) return null;
            var container = dnbSpan;
            for (var i = 0; i < 10; i++) {
                container = container.parentElement;
                if (!container) break;
                var btns = Array.from(container.querySelectorAll('[data-testid="fixture-outcome"]'));
                if (btns.length >= 2) return btns.map(b => b.innerText.trim());
            }
            return null;
        """)
        if not result:
            return None
        # Dédupliquer en gardant l'ordre
        seen, unique = set(), []
        for t in result:
            key = t.split("\n")[0].strip().lower()
            if key not in seen:
                seen.add(key)
                unique.append(t)
        idx = team_idx - 1  # team 1 → index 0, team 2 → index 1
        if idx < len(unique):
            parts = unique[idx].split("\n")
            for p in parts:
                try:
                    v = float(p.replace(",", "."))
                    if 1.01 < v < 200:
                        return v
                except ValueError:
                    pass
        return None

    def get_odds(self, driver, match_url: str, selection: str, categorie: str) -> Optional[float]:
        try:
            driver.get(match_url)
            _human_wait(1.5, 2.5)

            # Handicap X (0) = Draw No Bet pour l'équipe X
            import re as _re
            m = _re.match(r'handicap\s*([12])\s*\(0\)', selection.lower().strip())
            if m:
                team_idx = int(m.group(1))
                v = self._find_dnb_outcome(driver, team_idx)
                if v:
                    log(f"[Stake] ✅ Cote DNB équipe {team_idx}: {v}", "info")
                    return v
                log(f"[Stake] Cote DNB non trouvée pour équipe {team_idx}", "warning")
                return None

            sport_id = _detect_sport_from_url(match_url)
            label_bk = get_label("Stake", sport_id, selection)
            search_label = (label_bk or selection).lower()

            odds_els = driver.find_elements(By.CSS_SELECTOR,
                "[class*='odd'], [class*='Odd'], [class*='price'], [data-test*='odd']")
            for el in odds_els:
                parent_text = driver.execute_script("""
                    var el = arguments[0].closest('[class*="market"], [class*="Market"], [class*="bet"]');
                    return el ? el.innerText : '';
                """, el)
                if search_label in (parent_text or "").lower():
                    raw = el.text.strip().replace(",", ".")
                    try:
                        v = float(raw)
                        if 1.01 < v < 200:
                            return v
                    except ValueError:
                        pass

            log(f"[Stake] Cote non trouvée pour: {selection}", "warning")
            return None
        except Exception as e:
            log(f"[Stake] Erreur get_odds: {e}", "error")
            return None

    # ── Placement ────────────────────────────────────────────────────────

    def _click_dnb_outcome(self, driver, team_idx: int) -> bool:
        """Clique sur le bouton Draw No Bet pour team_idx (1 ou 2)."""
        clicked = driver.execute_script("""
            var teamIdx = arguments[0];
            var spans = Array.from(document.querySelectorAll('span'));
            var dnbSpan = spans.find(s => s.textContent.trim().toLowerCase().includes('remboursé si match nul')
                                       || s.textContent.trim().toLowerCase().includes('draw no bet'));
            if (!dnbSpan) return false;
            var container = dnbSpan;
            for (var i = 0; i < 10; i++) {
                container = container.parentElement;
                if (!container) break;
                var btns = Array.from(container.querySelectorAll('[data-testid="fixture-outcome"]'));
                if (btns.length >= 2) {
                    // Dédupliquer par premier label
                    var seen = {}, unique = [];
                    for (var b of btns) {
                        var k = b.innerText.trim().split('\\n')[0].trim().toLowerCase();
                        if (!seen[k]) { seen[k] = true; unique.push(b); }
                    }
                    var btn = unique[teamIdx - 1];
                    if (btn) { btn.scrollIntoView({behavior:'instant',block:'center'}); btn.click(); return true; }
                }
            }
            return false;
        """, team_idx)
        return bool(clicked)

    def place_bet(self, driver, match_url: str, selection: str, categorie: str, mise: float, dry_run: bool = False) -> bool:
        try:
            driver.get(match_url)
            _human_wait(1.5, 2.5)

            # Handicap X (0) = Draw No Bet pour l'équipe X
            import re as _re
            m = _re.match(r'handicap\s*([12])\s*\(0\)', selection.lower().strip())
            if m:
                team_idx = int(m.group(1))
                if not self._click_dnb_outcome(driver, team_idx):
                    log(f"[Stake] ❌ Bouton DNB équipe {team_idx} non trouvé", "error")
                    return False
                log(f"[Stake] ✅ Clic DNB équipe {team_idx}", "info")
                _human_wait(0.8, 1.5)
                # Saisir la mise et confirmer (code commun en bas)
                clicked = True
            else:
                sport_id = _detect_sport_from_url(match_url)
                label_bk = get_label("Stake", sport_id, selection)
                search_label = (label_bk or selection).lower()

                # Vider le betslip AVANT de cliquer (évite reset post-clic)
                try:
                    reset = driver.find_elements(By.CSS_SELECTOR, '[data-testid="reset-betslip"]')
                    if reset:
                        reset[0].click()
                        time.sleep(0.8)
                except Exception:
                    pass

                bet_btns = driver.find_elements(By.CSS_SELECTOR,
                    "button[class*='outcome'], [class*='odd'], [class*='Odd'], [class*='price'], [data-test*='odd']")
                clicked = False
                for btn in bet_btns:
                    parent_text = driver.execute_script("""
                        var el = arguments[0].closest('[class*="market"], [class*="Market"], [class*="bet"]');
                        return el ? el.innerText : '';
                    """, btn)
                    if search_label in (parent_text or "").lower():
                        driver.execute_script("arguments[0].click();", btn)
                        clicked = True
                        log(f"[Stake] ✅ Clic sélection: {selection}", "info")
                        break

            if not clicked:
                log(f"[Stake] ❌ Bouton cote non trouvé pour: {selection}", "error")
                return False

            # Pour DNB : vider betslip puis re-cliquer (déjà géré en amont pour std bets)
            if m:
                try:
                    reset = driver.find_elements(By.CSS_SELECTOR, '[data-testid="reset-betslip"]')
                    if reset:
                        reset[0].click()
                        time.sleep(0.8)
                except Exception:
                    pass
                _human_wait(0.3, 0.5)
                self._click_dnb_outcome(driver, team_idx)

            # Attente polling pour la mise input (jusqu'à 8s)
            mise_input = None
            for _ in range(16):
                time.sleep(0.5)
                for sel in ['[data-testid="input-bet-amount"]', 'input[type="number"][class*="spacing"]', 'input[type="number"]']:
                    els = driver.find_elements(By.CSS_SELECTOR, sel)
                    if els and els[0].is_displayed():
                        mise_input = els[0]
                        break
                if mise_input:
                    break

            if mise_input:
                driver.execute_script("arguments[0].scrollIntoView({behavior:'instant',block:'center'});", mise_input)
                mise_input.click()
                time.sleep(0.3)
                mise_input.send_keys(Keys.CONTROL + "a")
                mise_input.send_keys(str(mise))
                driver.execute_script("""
                    arguments[0].dispatchEvent(new Event('input', {bubbles: true}));
                    arguments[0].dispatchEvent(new Event('change', {bubbles: true}));
                """, mise_input)
                _human_wait(0.5, 1.0)
            else:
                log("[Stake] ⚠️ Input mise non trouvé, tentative sans mise", "warning")

            if dry_run:
                log("[Stake] 🧪 dry-run — pari NON confirmé (simulation)", "info")
                return True

            # Bouton Parier via JS (contourne les overlays)
            _human_wait(0.5, 0.8)
            parier_clicked = driver.execute_script("""
                var btn = document.querySelector('[data-testid="betSlip-place-bets-button"]');
                if (btn && !btn.disabled) { btn.click(); return true; }
                return false;
            """)

            if parier_clicked:
                _human_wait(2.0, 3.0)
                log("[Stake] ✅ Pari placé", "info")
                return True

            log("[Stake] ❌ Bouton confirmation non trouvé", "error")
            return False
        except Exception as e:
            log(f"[Stake] Erreur place_bet: {e}", "error")
            return False

    # ── Same Game Multi (MyMatch combiné) ────────────────────────────────

    def place_same_game_multi(self, driver, match_url: str,
                              combined_events: List[Dict], mise: float,
                              equipe_1: str = "", equipe_2: str = "", dry_run: bool = False) -> bool:
        """
        Place un pari combiné sur le même match (SGM — "Pari Multiple sur un Même Match").

        Flux réel Stake.bet (validé par inspection DOM) :
          1. Clic tab "Pari Multiple sur un Même Match"
          2. Clic sur chaque button.outcome dans .market (texte = "Label\\ncote")
             → Noms de joueurs inversés : "Harry Kane" → "Kane, Harry"
          3. Clic PHYSIQUE sur "Ajouter un pari" → le pari apparaît dans le betslip de droite
          4. Input mise : input[type='number'][placeholder='0.00']
          5. Clic sur bouton "Parier"
        """
        try:
            driver.get(match_url)
            _human_wait(2.0, 3.0)

            # ── 1. Cliquer sur le tab SGM (data-testid validé) ───────────
            sgm_clicked = False
            for sel in ['[data-testid="tab-customBet"]', 'button[data-testid*="customBet"]']:
                btns = driver.find_elements(By.CSS_SELECTOR, sel)
                if btns:
                    driver.execute_script(
                        "arguments[0].dispatchEvent(new MouseEvent('click', {bubbles:true}))", btns[0])
                    sgm_clicked = True
                    log(f"[Stake] ✅ Tab SGM cliqué (data-testid)", "info")
                    _human_wait(1.0, 1.5)
                    break
            # Fallback texte
            if not sgm_clicked:
                for btn in driver.find_elements(By.CSS_SELECTOR, "button"):
                    txt = (btn.text or "").strip()
                    if "pari multiple sur un même match" in txt.lower() or "same game" in txt.lower():
                        driver.execute_script(
                            "arguments[0].dispatchEvent(new MouseEvent('click', {bubbles:true}))", btn)
                        sgm_clicked = True
                        log(f"[Stake] ✅ Tab SGM cliqué (texte): '{txt[:50]}'", "info")
                        _human_wait(1.0, 1.5)
                        break

            if not sgm_clicked:
                log("[Stake] ⚠️ Tab SGM non trouvé", "warning")

            # ── 2. Sélectionner chaque événement ─────────────────────────
            selections_clicked = 0
            for event in combined_events:
                selection = event.get("selection", "")
                intitule  = event.get("intitule", "")

                sport_id = _detect_sport_from_url(match_url)
                label_bk = get_label("Stake", sport_id, selection)
                base     = (label_bk or selection).strip()

                # Stake affiche les joueurs "Nom, Prénom" → générer les variantes
                search_variants = [base.lower()]
                parts = base.split()
                if len(parts) == 2:
                    search_variants.append(f"{parts[1]}, {parts[0]}".lower())
                    search_variants.append(parts[1].lower())
                if intitule:
                    words = intitule.split()
                    if len(words) >= 2:
                        search_variants.append(words[-1].lower())

                log(f"[Stake] Recherche SGM: {search_variants}", "info")

                def _fetch_sgm_buttons():
                    # Attendre que les boutons soient présents (jusqu'à 4s)
                    for _w in range(8):
                        btns = driver.find_elements(By.CSS_SELECTOR, '[data-testid="fixture-outcome"]')
                        if not btns:
                            btns = driver.find_elements(By.CSS_SELECTOR, ".market button.outcome")
                        if not btns:
                            btns = driver.find_elements(By.CSS_SELECTOR, "button[class*='outcome']")
                        if btns:
                            return btns
                        time.sleep(0.5)
                    log(f"[Stake] ⚠️ _fetch_sgm_buttons: 0 boutons trouvés après 4s", "warning")
                    return []

                clicked = False
                # Re-fetch avant chaque tentative (DOM Stake rechargé après tab click ou scroll)
                outcome_btns = _fetch_sgm_buttons()

                for idx, btn in enumerate(outcome_btns):
                    try:
                        btn_label = (btn.text or "").strip().lower().split("\n")[0].strip()
                        if any(v in btn_label for v in search_variants):
                            driver.execute_script(
                                "arguments[0].scrollIntoView({behavior:'instant',block:'center'});", btn)
                            _human_wait(0.3, 0.5)
                            btn.click()
                            clicked = True
                            selections_clicked += 1
                            log(f"[Stake] ✅ SGM sélection: '{btn_label[:50]}'", "info")
                            _human_wait(0.6, 1.0)
                            break
                    except Exception:
                        # Stale element — re-fetch et réessayer depuis le début
                        outcome_btns = _fetch_sgm_buttons()
                        for btn2 in outcome_btns:
                            try:
                                lbl = (btn2.text or "").strip().lower().split("\n")[0].strip()
                                if any(v in lbl for v in search_variants):
                                    driver.execute_script(
                                        "arguments[0].scrollIntoView({behavior:'instant',block:'center'});", btn2)
                                    _human_wait(0.3, 0.5)
                                    btn2.click()
                                    clicked = True
                                    selections_clicked += 1
                                    log(f"[Stake] ✅ SGM sélection (re-fetch): '{lbl[:50]}'", "info")
                                    _human_wait(0.6, 1.0)
                                    break
                            except Exception:
                                continue
                        break

                if not clicked:
                    # Fallback IA — re-fetch pour avoir des éléments frais
                    outcome_btns = _fetch_sgm_buttons()
                    all_texts = []
                    for b in outcome_btns:
                        try:
                            t = (b.text or "").strip()
                            if t:
                                all_texts.append(t)
                        except Exception:
                            continue
                    if all_texts:
                        # Enrichir l'event avec les équipes pour que l'IA comprenne 1X/X2
                        enriched_event = dict(event)
                        if equipe_1:
                            enriched_event["equipe_1"] = equipe_1
                        if equipe_2:
                            enriched_event["equipe_2"] = equipe_2
                        ai_label = _ai_resolve_outcome(all_texts, enriched_event)
                        if ai_label:
                            ai_lower = ai_label.lower()
                            # Re-fetch encore une fois avant de cliquer
                            outcome_btns = _fetch_sgm_buttons()
                            for btn in outcome_btns:
                                try:
                                    btn_label = (btn.text or "").strip().lower().split("\n")[0].strip()
                                    if ai_lower in btn_label or btn_label in ai_lower:
                                        driver.execute_script(
                                            "arguments[0].scrollIntoView({behavior:'instant',block:'center'});", btn)
                                        _human_wait(0.3, 0.5)
                                        btn.click()
                                        clicked = True
                                        selections_clicked += 1
                                        log(f"[Stake] ✅ SGM IA sélection: '{btn.text.strip()[:50]}'", "info")
                                        _human_wait(0.6, 1.0)
                                        break
                                except Exception:
                                    continue

                if not clicked:
                    log(f"[Stake] ❌ Sélection SGM non trouvée: {selection} / {intitule}", "error")

            if selections_clicked < 2:
                log(f"[Stake] ❌ Seulement {selections_clicked} sélection(s) SGM — minimum 2 requis", "error")
                return False

            _human_wait(0.8, 1.2)

            # ── 3. Cliquer "Ajouter un pari" pour envoyer au betslip ──────
            # Utilise dispatchEvent pour compatibilité Svelte
            ajouter_clicked = False
            for btn in driver.find_elements(By.CSS_SELECTOR, "button"):
                if "ajouter un pari" in (btn.text or "").lower():
                    btn.click()  # vrai clic nécessaire pour déclencher l'état Svelte
                    ajouter_clicked = True
                    log("[Stake] ✅ 'Ajouter un pari' cliqué", "info")
                    _human_wait(2.0, 2.5)
                    break

            if not ajouter_clicked:
                log("[Stake] ❌ Bouton 'Ajouter un pari' non trouvé", "error")
                return False

            # ── 4. Saisir la mise dans le betslip de droite ───────────────
            # Polling 8s — betslip Stake se charge de façon async
            mise_input = None
            for _ in range(20):
                time.sleep(0.5)
                # Chercher via JS sans contrainte is_displayed (betslip peut être hors viewport)
                el = driver.execute_script("""
                    // Chercher l'input de mise (placeholder="0.00") et exclure la recherche
                    var sels = [
                        '[data-testid="input-bet-amount"]',
                        'input[type="number"][placeholder="0.00"]',
                        'input[type="number"]'
                    ];
                    for (var s of sels) {
                        var all = Array.from(document.querySelectorAll(s));
                        // Exclure les inputs avec placeholder contenant "recherch" ou "search"
                        var filtered = all.filter(function(el) {
                            var ph = (el.placeholder || '').toLowerCase();
                            return ph.indexOf('recherch') === -1 && ph.indexOf('search') === -1;
                        });
                        if (filtered.length > 0) return filtered[0];
                    }
                    return null;
                """)
                if el:
                    mise_input = el
                    break

            if not mise_input:
                log("[Stake] ❌ Input de mise SGM non trouvé après 10s", "error")
                return False

            driver.execute_script("arguments[0].scrollIntoView({behavior:'instant',block:'center'});", mise_input)
            _human_wait(0.3, 0.5)
            # Triple-clic pour sélectionner tout le contenu
            from selenium.webdriver.common.action_chains import ActionChains
            from selenium.webdriver.common.keys import Keys
            ActionChains(driver).triple_click(mise_input).perform()
            time.sleep(0.2)
            mise_input.send_keys(Keys.DELETE)
            time.sleep(0.1)
            # Typer chaque caractère individuellement pour déclencher le binding Svelte
            mise_str = str(mise)
            for ch in mise_str:
                mise_input.send_keys(ch)
                time.sleep(0.05)
            # Forcer les events Svelte au cas où
            driver.execute_script("""
                arguments[0].dispatchEvent(new Event('input', {bubbles: true}));
                arguments[0].dispatchEvent(new Event('change', {bubbles: true}));
                arguments[0].dispatchEvent(new KeyboardEvent('keyup', {bubbles: true}));
            """, mise_input)
            log(f"[Stake] ✅ Mise saisie: {mise}€", "info")
            _human_wait(0.5, 1.0)

            if dry_run:
                log(f"[Stake] 🧪 dry-run — pari SGM NON confirmé (simulation, {selections_clicked} sélections @ {mise}€)", "info")
                return True

            # ── 5. Cliquer "Parier" — re-chercher après saisie (DOM mis à jour) ──
            _human_wait(0.8, 1.2)
            parier_clicked = False
            for attempt in range(5):
                try:
                    parier_btns = driver.find_elements(By.CSS_SELECTOR, "button")
                    for btn in parier_btns:
                        try:
                            txt = (btn.text or "").strip().lower()
                            if txt == "parier":
                                driver.execute_script("arguments[0].scrollIntoView({behavior:'instant',block:'center'});", btn)
                                _human_wait(0.3, 0.5)
                                is_disabled = driver.execute_script("return arguments[0].disabled;", btn)
                                if is_disabled:
                                    log(f"[Stake] Bouton 'Parier' désactivé (tentative {attempt+1}/5), attente...", "warning")
                                    break
                                driver.execute_script("arguments[0].click();", btn)
                                parier_clicked = True
                                break
                        except Exception:
                            continue
                    if parier_clicked:
                        break
                    _human_wait(0.8, 1.2)
                except Exception:
                    _human_wait(0.5, 0.8)

            if parier_clicked:
                _human_wait(2.0, 3.5)
                log(f"[Stake] ✅ Pari SGM confirmé ({selections_clicked} sélections @ {mise}€)", "info")
                return True

            log("[Stake] ❌ Bouton 'Parier' non trouvé ou désactivé", "error")
            return False

        except Exception as e:
            log(f"[Stake] Erreur place_same_game_multi: {e}", "error")
            return False

    # ── Bridge (extension Chrome) ────────────────────────────────────────
    # Même principe que 1xBet/XBetScraper : si l'extension est connectée sur le
    # port dédié Stake (StakeBridge, 10101), on pilote l'onglet via l'extension au
    # lieu de Selenium. Résolution de labels/variantes de noms identique à la
    # version Selenium (BetLabelsDB), seule la couche DOM change.
    # Limite connue v1 : pas de fallback IA (_ai_resolve_outcome) si le premier
    # essai de label échoue, contrairement à la version Selenium — à ajouter si
    # le matching direct s'avère insuffisant en usage réel.

    def _build_search_variants(self, selection: str, sport_id: str, intitule: str = "",
                                equipe_1: str = "", equipe_2: str = "",
                                equipe_1_resolved: str = "", equipe_2_resolved: str = "") -> List[str]:
        # Normalise None -> "" pour equipe_1/equipe_2(_resolved) -- ces paramètres
        # ont une valeur par défaut "" dans la signature, mais un appelant qui passe
        # explicitement None (ex: équipe manquante dans l'extraction IA, cf.
        # getTextFromImageGPT.py "ne laisse jamais equipe_2 vide") contourne ce
        # défaut. Erreur constatée le 2026-10-28 : "'NoneType' object has no
        # attribute 'lower'" sur un pari "Kevin Durant vs None" -- un crash Python
        # brut au lieu d'un échec propre (match_not_found), qui masquait la vraie
        # cause (équipe manquante) derrière une trace incompréhensible.
        equipe_1 = equipe_1 or ""
        equipe_2 = equipe_2 or ""
        equipe_1_resolved = equipe_1_resolved or ""
        equipe_2_resolved = equipe_2_resolved or ""
        sel_upper = (selection or "").strip().upper()
        scorer_m = _PLAYER_SCORER_RE.match((selection or "").strip())
        if sel_upper in ("V1", "V2") and (equipe_1 or equipe_2):
            # "V1"/"V2" (vainqueur du match) ne correspond à AUCUN texte affiché par
            # Stake, qui montre toujours le nom du joueur/équipe, jamais "V1" -- sans
            # cette traduction, la recherche par label ("v1") ne matche jamais rien
            # (constaté le 2026-10-28 : outcome_not_found systématique). get_label
            # n'est pas pertinent ici (ce n'est pas un nom de marché mappable).
            base = (equipe_1 if sel_upper == "V1" else equipe_2).strip()
            resolved = (equipe_1_resolved if sel_upper == "V1" else equipe_2_resolved).strip()
            if resolved and resolved.lower() != base.lower():
                # Le nom affiché par Stake peut différer du nom extrait par l'IA au-delà
                # d'une simple variation d'accent/virgule -- traduction complète entre
                # langues (ex: "Venise" vs "Venezia" affiché par Stake, constaté le
                # 2026-11-01 : "venise" ne matche jamais "Venezia", échec systématique
                # côté SGM). equipe_X_resolved vient du nom déjà confirmé par la
                # recherche/l'IA lors de la résolution du match -- le réutiliser ici
                # évite de redemander à l'IA pour chaque jambe d'un même pari.
                variants = [base.lower(), resolved.lower()]
                parts = resolved.split()
                if len(parts) == 2:
                    variants.append(f"{parts[1]}, {parts[0]}".lower())
                    variants.append(parts[1].lower())
                return variants
        elif sel_upper in ("1X", "X2", "12") and (equipe_1 or equipe_2):
            # Double chance : Stake affiche "{équipe} ou Match nul" / "Match nul ou
            # {équipe}" / "{équipe1} ou {équipe2}", jamais "1X"/"X2"/"12" littéralement
            # -- même traduction que V1/V2 ci-dessus, jamais faite avant ce jour
            # (découvert le 2026-11-02 sur un vrai ticket MyMatch Atalanta/Parme :
            # jambe "1X" introuvable en l'état, aucun bouton Stake ne contient "1x").
            e1 = equipe_1.strip()
            e2 = equipe_2.strip()
            e1r = equipe_1_resolved.strip() or e1
            e2r = equipe_2_resolved.strip() or e2
            if sel_upper == "1X":
                variants = [f"{e1} ou match nul".lower(), f"{e1r} ou match nul".lower()]
            elif sel_upper == "X2":
                variants = [f"match nul ou {e2}".lower(), f"match nul ou {e2r}".lower()]
            else:  # "12"
                variants = [f"{e1} ou {e2}".lower(), f"{e1r} ou {e2r}".lower()]
            seen = set()
            variants = [v for v in variants if not (v in seen or seen.add(v))]
            return variants
        elif scorer_m:
            # "{Joueur} - Oui" (buteur à tout moment, pivot IA) : Stake n'offre pas
            # toujours ce marché binaire Oui/Non -- mais le marché "Buts du joueur"
            # (seuils 1+/2+/3+) est quasi systématiquement présent, et "1+" est
            # l'équivalent exact de "marque à tout moment" (constaté le 2026-10-30,
            # cf. "Doue, Desire 1+" @ 1,99 sur Le Havre-PSG). On essaie chaque mot du
            # nom (accents retirés -- Stake orthographie parfois sans, ex: "Doue" pour
            # "Doué") comme variante, le bouton "1+" étant listé avant "2+"/"3+" pour
            # un même joueur donc trouvé en premier par la recherche par sous-chaîne.
            player_name = scorer_m.group(1).strip()
            base = player_name
            variants = []
            for word in player_name.split():
                ascii_word = _ud.normalize('NFKD', word).encode('ascii', 'ignore').decode('ascii').lower()
                if ascii_word and ascii_word not in variants:
                    variants.append(ascii_word)
            if intitule:
                words = intitule.split()
                if len(words) >= 2:
                    variants.append(words[-1].lower())
            return variants
        else:
            label_bk = get_label("Stake", sport_id, selection)
            base = (label_bk or selection).strip()
        variants = [base.lower()]
        parts = base.split()
        if len(parts) == 2:
            variants.append(f"{parts[1]}, {parts[0]}".lower())
            variants.append(parts[1].lower())
        if intitule:
            words = intitule.split()
            if len(words) >= 2:
                variants.append(words[-1].lower())
        return variants

    def _bridge_search_match(self, equipe_1: str, equipe_2: str, sport: str) -> "tuple[Optional[str], str, str]":
        from Functions.Bookmakers.StakeBridge import stake_bridge
        # Garde None -> "" (cf. _build_search_variants) -- premier point d'entrée
        # du flux de placement, donc le plus tôt où un equipe_1/equipe_2 manquant
        # peut faire planter la recherche avant même d'atteindre les autres gardes.
        equipe_1 = equipe_1 or ""
        equipe_2 = equipe_2 or ""
        sport_slug = SPORTS_MAP.get(str(sport), "soccer")
        stake_bridge.navigate(f"{STAKE_URL}/fr/sports/{sport_slug}")
        # navigate() attend l'événement 'complete' du chargement de page, mais le
        # SPA Stake continue de s'hydrater/rendre après ça -- sans cette pause, la
        # recherche peut tomber sur un DOM pas encore interactif et retourner 0
        # candidat (constaté le 2026-10-28, intermittent).
        time.sleep(1)

        # Comparaison par ENSEMBLE de mots, pas par sous-chaîne exacte -- Stake
        # affiche "Djokovic, Novak" (virgule) et ordonne parfois le nom dans l'URL en
        # "novak-djokovic" (prénom d'abord), alors que equipe_1/equipe_2 (extraction
        # IA) sont en "Nom Prénom". Un match par sous-chaîne/slug exact ratait donc
        # systématiquement ces cas (constaté le 2026-10-29), forçant un appel IA
        # (coût + dépendance au crédit API) pour un cas pourtant non ambigu. Accents
        # normalisés (ex: "Jerome" extrait vs "Jérôme" affiché par Stake) avant
        # tokenisation, sinon [a-z0-9]+ fragmente le mot accentué et rate le match.
        def _words(s: str) -> set:
            import unicodedata as _ud
            ascii_s = _ud.normalize('NFKD', s).encode('ascii', 'ignore').decode('ascii')
            return set(_re_module.findall(r'[a-z0-9]+', ascii_s.lower()))

        def _split_candidate_names(text: str) -> "tuple[str, str]":
            """Extrait (nom1, nom2) depuis le texte brut d'un candidat Stake. Format
            observé en pratique (constaté le 2026-11-01, ex: "Côme 1907 - Venezia") :
            une seule ligne séparée par " - ", pas par un saut de ligne comme le texte
            des candidats de recherche (search_match) le suggérait. Ordre = ordre
            d'affichage Stake, PAS forcément domicile/extérieur du billet -- voir
            _assign_resolved_names."""
            raw = text or ""
            parts = [p.strip() for p in raw.split("\n") if p.strip()]
            if len(parts) < 2:
                parts = [p.strip() for p in raw.split(" - ") if p.strip()]
            if len(parts) < 2:
                parts = [p.strip() for p in raw.split(" vs ") if p.strip()]
            if len(parts) >= 2:
                return parts[0], parts[1]
            return "", ""

        def _assign_resolved_names(n1: str, n2: str) -> "tuple[str, str]":
            """Associe n1/n2 (ordre d'affichage Stake) à equipe_1/equipe_2 (ordre
            billet) par recouvrement de mots -- l'ordre d'affichage Stake ne
            correspond pas toujours à l'ordre domicile/extérieur utilisé par le
            tipster. Repli sur l'ordre brut si aucun recouvrement détecté."""
            if not n1 and not n2:
                return "", ""
            w1, w2 = _words(n1), _words(n2)
            if (w1 & e1_words) or (w2 & e2_words):
                return n1, n2
            if (w1 & e2_words) or (w2 & e1_words):
                return n2, n1
            return n1, n2

        e1_words = _words(equipe_1)
        e2_words = _words(equipe_2)

        _surnoms_cache = {}

        def _surnoms_surs(equipe: str, mots: set) -> list:
            """Autres noms AuxoTracker assez précis pour valider un match dès le 1er
            essai ("Los Angeles Clippers" -> "LA Clippers"). Écarte les noms d'un seul
            mot ("New" validerait New York pour New Orleans, "Nets" Brooklyn pour
            Charlotte) et ceux moins précis que le nom du ticket : ils ne servent
            que dans le repli plus bas."""
            if equipe not in _surnoms_cache:
                try:
                    from Functions.getTextFromImageGPT import _names_from_api
                    noms = _names_from_api(equipe, str(sport)) if equipe else set()
                except Exception:
                    noms = set()
                variantes = [_words(n) for n in noms or set()]
                _surnoms_cache[equipe] = [v for v in variantes if len(v) >= 2 and not v <= mots]
            return _surnoms_cache[equipe]

        def _try_exact_match(equipe: str = equipe_1):
            resp = stake_bridge.search_match(equipe)
            candidates = resp.get("candidates") or []
            for c in candidates:
                t_words = _words(c["text"])
                href_words = _words(c["url"])
                if (e1_words <= t_words and e2_words <= t_words) or (e1_words <= href_words and e2_words <= href_words):
                    log(f"[Stake/bridge] ✅ Match exact: {c['text'][:60]}", "info")
                    n1, n2 = _split_candidate_names(c["text"])
                    return c["url"], n1, n2, candidates
            if candidates and e1_words and e2_words:
                v1 = [e1_words] + _surnoms_surs(equipe_1, e1_words)
                v2 = [e2_words] + _surnoms_surs(equipe_2, e2_words)
                trouves = [c for c in candidates
                           if any(v <= _words(c["text"]) or v <= _words(c["url"]) for v in v1)
                           and any(v <= _words(c["text"]) or v <= _words(c["url"]) for v in v2)]
                # Plusieurs matchs possibles = doute : on laisse la suite trancher.
                if len({c["url"] for c in trouves}) == 1:
                    c = trouves[0]
                    log(f"[Stake/bridge] ✅ Match via surnoms (1er essai): {c['text'][:60]}", "info")
                    n1, n2 = _split_candidate_names(c["text"])
                    return c["url"], n1, n2, candidates
            return None, "", "", candidates

        url, n1, n2, candidates = _try_exact_match()
        if not url and not candidates:
            # Repli : un premier essai à 0 candidat est parfois un faux négatif
            # transitoire -- avant le 2026-11-02 seul le cas "candidats présents
            # mais aucun match exact" plus bas bénéficiait d'un retry, pas
            # celui-ci (0 candidat), laissant échouer des matchs pourtant
            # trouvables l'instant d'après (constaté sur un pari NBA réel :
            # succès "Match exact" sur un essai, "Aucun candidat" quelques
            # secondes plus tard sur un retraitement du même pari -- cause
            # exacte encore non confirmée, possiblement une requête concurrente
            # sur un autre onglet Stake du bridge 1xBet/main-1.py en parallèle).
            time.sleep(1.5)
            url, n1, n2, candidates = _try_exact_match()
        if not url and equipe_2:
            # Repli : Stake peut nommer equipe_1 autrement ("Étoile Rouge" -> "KK
            # Crvena zvezda", constaté le 2026-12-23) alors que l'adversaire, lui, est
            # trouvable. Les candidats s'ajoutent, le choix se fait plus bas.
            url, n1, n2, candidates_2 = _try_exact_match(equipe_2)
            connus = {c["url"] for c in candidates}
            candidates = candidates + [c for c in candidates_2 if c["url"] not in connus]
        if url:
            e1r, e2r = _assign_resolved_names(n1, n2)
            return url, e1r, e2r
        if not candidates:
            log(f"[Stake/bridge] Aucun candidat match trouvé pour: {equipe_1} vs {equipe_2}", "warning")
            return None, "", ""

        # Repli : liste de candidats parfois instable/incomplète d'un appel à
        # l'autre (constaté le 2026-10-29) -- une 2e recherche après une courte
        # pause retrouve souvent le match exact sans avoir besoin de l'IA.
        time.sleep(1.5)
        url, n1, n2, candidates_1 = _try_exact_match()
        connus = {c["url"] for c in candidates}
        candidates = candidates + [c for c in candidates_1 if c["url"] not in connus]
        if url:
            e1r, e2r = _assign_resolved_names(n1, n2)
            return url, e1r, e2r
        if not candidates:
            log(f"[Stake/bridge] Aucun candidat match trouvé pour: {equipe_1} vs {equipe_2}", "warning")
            return None, "", ""

        # Repli : abréviations ("Paris SG" vs "Paris Saint-Germain" affiché par
        # Stake) -- aucune comparaison textuelle ne peut deviner ce genre
        # d'équivalence. L'API AuxoTracker (déjà utilisée ailleurs dans ce projet,
        # cf. get_player_nickname/_names_from_api dans Functions_stats.py et
        # getTextFromImageGPT.py) connaît déjà ces correspondances nom/surnom --
        # gratuit et déterministe, contrairement à l'IA (coût + dépend du crédit
        # API, qui s'est épuisé plusieurs fois ce soir). Tentée avant l'IA, pas à
        # la place : ne couvre que les équipes/joueurs déjà en base AuxoTracker.
        try:
            from Functions.getTextFromImageGPT import _names_from_api

            def _auxotracker_names(team: str) -> set:
                # Nom complet uniquement : l'ancien repli sur le premier mot ramenait
                # des centaines d'équipes sans rapport ("Al" -> 301 noms) et a validé
                # Fulham-Brighton pour Al Ahli-Al Nassr (constaté le 2026-12-23). Les
                # abréviations ("Paris SG") sont laissées à l'IA juste en dessous.
                names = _names_from_api(team, str(sport)) or set()
                return names

            # Chaque variante (nom officiel OU un surnom) est testée comme
            # alternative COMPLÈTE au texte original, pas fusionnée dans un seul
            # pool -- "Paris SG" + surnom "Paris Saint-Germain" ne doivent pas être
            # exigés simultanément dans le candidat Stake, l'un OU l'autre suffit.
            e1_variants = [e1_words] + [_words(n) for n in _auxotracker_names(equipe_1)]
            e2_variants = [e2_words] + [_words(n) for n in _auxotracker_names(equipe_2)]
            # Surnom d'un seul mot très court ("New") = trop vague : il validait
            # New York pour New Orleans (constaté le 2026-12-23).
            e1_variants = [v for v in e1_variants if v and (v == e1_words or len(v) > 1 or len(next(iter(v))) > 3)]
            e2_variants = [v for v in e2_variants if v and (v == e2_words or len(v) > 1 or len(next(iter(v))) > 3)]
            for c in candidates:
                t_words = _words(c["text"])
                href_words = _words(c["url"])
                e1_ok = any(v <= t_words or v <= href_words for v in e1_variants)
                e2_ok = any(v <= t_words or v <= href_words for v in e2_variants)
                if e1_ok and e2_ok:
                    log(f"[Stake/bridge] ✅ Match via surnoms AuxoTracker: {c['text'][:60]}", "info")
                    n1, n2 = _split_candidate_names(c["text"])
                    e1r, e2r = _assign_resolved_names(n1, n2)
                    return c["url"], e1r, e2r
        except Exception as e:
            log(f"[Stake/bridge] Repli surnoms AuxoTracker indisponible: {e}", "warning")

        log(f"[Stake/bridge] Résolution IA pour: {equipe_1} vs {equipe_2} ({len(candidates)} candidats)", "info")
        url, resolved_text = _ai_resolve_match(candidates, equipe_1, equipe_2)
        if url:
            n1, n2 = _split_candidate_names(resolved_text)
            e1r, e2r = _assign_resolved_names(n1, n2)
            # Nouvelle correspondance découverte par l'IA (pas déjà connue d'AuxoTracker,
            # sinon le repli "surnoms AuxoTracker" juste au-dessus l'aurait trouvée) --
            # la signaler pour enrichir teams.nickname, afin que la prochaine fois
            # teams/search trouve directement la correspondance sans re-solliciter l'IA.
            try:
                from Functions.getTextFromImageGPT import report_team_nickname
                if e1r and e1r.lower() != equipe_1.strip().lower():
                    report_team_nickname(sport, e1r, equipe_1)
                if e2r and e2r.lower() != equipe_2.strip().lower():
                    report_team_nickname(sport, e2r, equipe_2)
            except Exception as e:
                log(f"[Stake/bridge] Signalement nickname AuxoTracker indisponible: {e}", "warning")
            return url, e1r, e2r
        log(f"[Stake/bridge] Match non trouvé: {equipe_1} vs {equipe_2}", "warning")
        return None, "", ""

    def _bridge_get_odds(self, match_url: str, selection: str, sport: str,
                          equipe_1: str = "", equipe_2: str = "",
                          equipe_1_resolved: str = "", equipe_2_resolved: str = "",
                          intitule: str = "") -> Optional[float]:
        from Functions.Bookmakers.StakeBridge import stake_bridge
        stake_bridge.navigate(match_url)

        import re as _re
        sport_id = _detect_sport_from_url(match_url) or str(sport)
        m = _re.match(r'handicap\s*([12])\s*\(0\)', selection.lower().strip())
        if m:
            resp = stake_bridge.get_dnb_odds(int(m.group(1)))
            return resp.get("odds") if resp.get("found") else None

        table_market = _match_table_market(selection, sport_id, equipe_1, equipe_2, intitule)
        if table_market:
            resp = stake_bridge.get_table_market_odds(table_market)
            if not resp.get("found"):
                if resp.get("reason") == "pari_indisponible":
                    self._last_bridge_error = _pari_indisponible(selection, table_market)
                print(f" [Stake/bridge] Cote non lue : {resp.get('reason') or resp.get('error') or 'inconnu'} ({selection})")
                return None
            joue = _selection_jouee(selection, table_market, resp.get("line"))
            if joue:
                log(f"[Stake/bridge] ⚠️ Seuil suspendu ({selection}) -> {joue} @ {resp.get('odds')}", "warning")
            return resp.get("odds")

        variants = self._build_search_variants(selection, sport_id, equipe_1=equipe_1, equipe_2=equipe_2,
                                                 equipe_1_resolved=equipe_1_resolved, equipe_2_resolved=equipe_2_resolved)
        resp = stake_bridge.get_odds(variants)
        if resp.get("found"):
            return resp.get("odds")

        # Fallback IA -- "limite connue v1" comblée le 2026-11-12 : aucune des
        # variantes de label n'a matché, mais des boutons d'issue SONT bien
        # affichés (candidates, cf. getOddsByLabel côté stake.js) -- demande à
        # Claude de choisir le bon parmi ceux réellement présents plutôt que
        # d'abandonner, pour les cas de formulation imprévus qu'aucune règle
        # regex/glossaire ne peut anticiper à l'avance.
        candidates = resp.get("candidates") or []
        if candidates:
            ai_label = _ai_resolve_outcome(candidates, {
                "intitule": intitule, "selection": selection,
                "equipe_1": equipe_1, "equipe_2": equipe_2,
            })
            if ai_label:
                resp2 = stake_bridge.get_odds([ai_label])
                if resp2.get("found"):
                    log(f"[Stake/bridge] ✅ Cote résolue par IA: '{ai_label}'", "info")
                    return resp2.get("odds")
        return None

    def _bridge_place_bet(self, match_url: str, selection: str, sport: str, mise: float,
                           equipe_1: str = "", equipe_2: str = "", dry_run: bool = False,
                           equipe_1_resolved: str = "", equipe_2_resolved: str = "",
                           intitule: str = "") -> bool:
        from Functions.Bookmakers.StakeBridge import stake_bridge
        stake_bridge.navigate(match_url)

        import re as _re
        sport_id = _detect_sport_from_url(match_url) or str(sport)
        m = _re.match(r'handicap\s*([12])\s*\(0\)', selection.lower().strip())
        table_market = None if m else _match_table_market(selection, sport_id, equipe_1, equipe_2, intitule)
        if m:
            resp = stake_bridge.place_bet(dnb_team_idx=int(m.group(1)), mise=mise, dry_run=dry_run)
        elif table_market:
            resp = stake_bridge.place_bet(handicap_market=table_market, mise=mise, dry_run=dry_run)
        else:
            variants = self._build_search_variants(selection, sport_id, equipe_1=equipe_1, equipe_2=equipe_2,
                                                     equipe_1_resolved=equipe_1_resolved, equipe_2_resolved=equipe_2_resolved)
            resp = stake_bridge.place_bet(search_labels=variants, mise=mise, dry_run=dry_run)

        if resp.get("success"):
            joue = _selection_jouee(selection, table_market, resp.get("line"))
            if joue:
                self._selections_jouees = {0: joue}
                self._cote_jouee = resp.get("line_odds")
            log("[Stake/bridge] 🧪 Pari simulé (non confirmé)" if resp.get("simulated") else "[Stake/bridge] ✅ Pari placé", "info")
            return True

        # Fallback IA -- même repli que _bridge_get_odds (2026-11-12) : si le
        # placement direct échoue mais que des boutons d'issue réels sont
        # remontés (candidates), réessaie en ciblant exactement le label que
        # l'IA a choisi parmi ceux-ci -- évite une incohérence avec la cote
        # déjà annoncée en demandant le MÊME choix (mêmes candidates, même
        # event) plutôt qu'un second avis indépendant.
        candidates = resp.get("candidates") or []
        if not m and not table_market and candidates:
            ai_label = _ai_resolve_outcome(candidates, {
                "intitule": intitule, "selection": selection,
                "equipe_1": equipe_1, "equipe_2": equipe_2,
            })
            if ai_label:
                resp2 = stake_bridge.place_bet(search_labels=[ai_label], mise=mise, dry_run=dry_run)
                if resp2.get("success"):
                    log(f"[Stake/bridge] ✅ Pari placé via résolution IA: '{ai_label}'", "info")
                    return True
                resp = resp2

        self._last_bridge_error = (_pari_indisponible(selection, table_market)
                                   if table_market and resp.get("reason") == "pari_indisponible"
                                   else resp.get("error") or "placement_failed")
        log(f"[Stake/bridge] ❌ Échec place_bet: {self._last_bridge_error}", "error")
        return False

    def _bridge_place_same_game_multi(self, match_url: str, combined_events: List[Dict], mise: float,
                                       equipe_1: str = "", equipe_2: str = "", dry_run: bool = False,
                                       equipe_1_resolved: str = "", equipe_2_resolved: str = "") -> bool:
        from Functions.Bookmakers.StakeBridge import stake_bridge
        stake_bridge.navigate(match_url)

        sport_id = _detect_sport_from_url(match_url)
        legs = []
        for event in combined_events:
            selection = event.get("selection", "")
            table_market = _match_table_market(selection, sport_id, equipe_1, equipe_2, event.get("intitule", ""))
            if table_market:
                legs.append({"handicap_market": table_market})
            else:
                variants = self._build_search_variants(
                    selection, sport_id, event.get("intitule", ""), equipe_1, equipe_2,
                    equipe_1_resolved=equipe_1_resolved, equipe_2_resolved=equipe_2_resolved)
                legs.append({"search_labels": variants})

        log(f"[Stake/bridge] SGM jambes envoyées: {legs}", "info")
        resp = stake_bridge.place_same_game_multi(legs, mise, dry_run=dry_run)
        leg_results = resp.get("legResults") or []
        joues = [_selection_jouee(e.get("selection", ""), leg.get("handicap_market"), r.get("line"))
                 for e, leg, r in zip(combined_events, legs, leg_results)]
        if resp.get("success"):
            if any(joues):
                self._selections_jouees = {0: " + ".join(j or e.get("selection", "") for j, e in zip(joues, combined_events))}
                self._cote_jouee = resp.get("totalOdds")
                log(f"[Stake/bridge] ⚠️ Seuil suspendu, combiné joué : {self._selections_jouees[0]} "
                    f"(cote Stake : {self._cote_jouee or 'non lue, celle du ticket est gardée'})", "warning")
            log(f"[Stake/bridge] 🧪 Pari SGM simulé ({resp.get('selectionsClicked')} sélections @ {mise}€, non confirmé)" if resp.get("simulated")
                else f"[Stake/bridge] ✅ Pari SGM confirmé ({resp.get('selectionsClicked')} sélections @ {mise}€)", "info")
            return True
        self._last_bridge_error = resp.get("error") or "placement_failed"
        indispo = [_pari_indisponible(e.get("selection", ""), leg["handicap_market"])
                   for e, leg, r in zip(combined_events, legs, leg_results) if r.get("reason") == "pari_indisponible"]
        if indispo:
            self._last_bridge_error = " ; ".join(indispo)
        log(f"[Stake/bridge] ❌ Échec SGM: {resp.get('error')} ({resp.get('selectionsClicked', 0)} sélection(s)) -- détail jambes: {resp.get('legResults')}", "error")
        return False

    def _bridge_place_multi_match_combo(self, matches_list: List[Dict], mise: float, dry_run: bool = False) -> Dict:
        """
        Combiné multi-matchs (accumulateur "classique", matchs différents -- par
        opposition au Same Game Multi qui combine des marchés du MÊME match).
        Stake construit automatiquement une section "Pari multiple" dans le betslip
        dès que 2+ jambes de matchs différents y sont ajoutées sans reset entre elles
        (validé par inspection manuelle le 2026-10-28) : chaque jambe est ajoutée en
        naviguant vers son match puis en cliquant la sélection, sans vider le betslip
        entre deux jambes (cf. StakeBridge.add_combo_leg).
        """
        from Functions.Bookmakers.StakeBridge import stake_bridge
        import re as _re

        result = {"bookmaker": self.name, "odds": None, "success": False, "error": None, "simulated": False}
        self._last_bridge_error = None

        for i, m in enumerate(matches_list):
            equipe_1 = m.get("equipe_1", "")
            equipe_2 = m.get("equipe_2", "")
            sport = str(m.get("sport", ""))
            selection = m.get("selection", "")

            match_url, equipe_1_resolved, equipe_2_resolved = self._bridge_search_match(equipe_1, equipe_2, sport)
            if not match_url:
                result["error"] = f"match_not_found:{equipe_1} vs {equipe_2}"
                return result
            stake_bridge.navigate(match_url)

            if i == 0:
                stake_bridge.reset_betslip()

            sport_id = _detect_sport_from_url(match_url) or sport
            dnb_m = _re.match(r'handicap\s*([12])\s*\(0\)', selection.lower().strip())
            table_market = None if dnb_m else _match_table_market(selection, sport_id, equipe_1, equipe_2, m.get("intitule", ""))

            if dnb_m:
                resp = stake_bridge.add_combo_leg(dnb_team_idx=int(dnb_m.group(1)))
            elif table_market:
                resp = stake_bridge.add_combo_leg(handicap_market=table_market)
            else:
                variants = self._build_search_variants(selection, sport_id, equipe_1=equipe_1, equipe_2=equipe_2,
                                                         equipe_1_resolved=equipe_1_resolved, equipe_2_resolved=equipe_2_resolved)
                resp = stake_bridge.add_combo_leg(search_labels=variants)

            if not resp.get("clicked"):
                result["error"] = (_pari_indisponible(selection, table_market)
                                   if table_market and resp.get("reason") == "pari_indisponible"
                                   else f"leg_not_found:{equipe_1} vs {equipe_2} ({selection})")
                return result
            joue = _selection_jouee(selection, table_market, resp.get("line"))
            if joue:
                result.setdefault("selections_jouees", {})[i] = joue
                selection = joue
            log(f"[Stake/bridge] ✅ Jambe combiné {i+1}/{len(matches_list)} ajoutée: {equipe_1} vs {equipe_2} | {selection}", "info")

        resp = stake_bridge.confirm_combo(mise, dry_run=dry_run)
        result["success"] = bool(resp.get("success"))
        result["simulated"] = dry_run and result["success"]
        if result["success"]:
            log(f"[Stake/bridge] 🧪 Combiné simulé ({len(matches_list)} jambes @ {mise}€, non confirmé)" if result["simulated"]
                else f"[Stake/bridge] ✅ Combiné confirmé ({len(matches_list)} jambes @ {mise}€)", "info")
        else:
            result["error"] = resp.get("error") or "placement_failed"
            log(f"[Stake/bridge] ❌ Échec confirmation combiné: {result['error']}", "error")
        return result

    # ── Interface router ─────────────────────────────────────────────────

    async def run(self, bet: Dict) -> Dict:
        import asyncio
        return await asyncio.get_event_loop().run_in_executor(None, self._run_sync, bet)

    async def fetch_odds(self, bet: Dict) -> Dict:
        import asyncio
        return await asyncio.get_event_loop().run_in_executor(None, self._fetch_odds_sync, bet)

    def _run_sync(self, bet: Dict) -> Dict:
        from Functions.Bookmakers.StakeBridge import is_connected as _stake_bridge_connected, stake_bridge
        trace_dir = bet.get('trace_dir')
        dry_run = bool(bet.get("dry_run", False))

        # Combiné multi-matchs (accumulateur, matchs différents) -- routé ici par
        # router.place_combined_bet quand Lollybet est désactivé. Flux entièrement
        # différent (navigation vers plusieurs matchs successifs) : géré à part,
        # pas de fallback Selenium (bridge requis).
        matches_list = bet.get("matches_list")
        if matches_list:
            if not _stake_bridge_connected():
                error = "dry_run_requires_bridge" if dry_run else "bridge_unavailable_for_combo"
                log(f"[Stake] ❌ Bridge non connecté — impossible de placer le combiné multi-matchs ({error})", "error")
                return {"bookmaker": self.name, "odds": None, "success": False, "error": error, "simulated": False}
            mise = float(bet.get("mise", 10))
            result = self._bridge_place_multi_match_combo(matches_list, mise, dry_run=dry_run)
            if not result.get("success"):
                BetTrace.capture_failure(trace_dir, result.get("error"), bridge=stake_bridge, tag="place_combo")
            return result

        if _stake_bridge_connected():
            result = {"bookmaker": self.name, "odds": None, "success": False,
                      "challenge_activated": False, "error": None, "simulated": False}
            try:
                equipe_1, equipe_2 = bet.get("equipe_1", ""), bet.get("equipe_2", "")
                sport = str(bet.get("sport", ""))
                match_url, equipe_1_resolved, equipe_2_resolved = self._bridge_search_match(equipe_1, equipe_2, sport)
                if not match_url:
                    result["error"] = "match_not_found"
                    BetTrace.capture_failure(trace_dir, "match_not_found", bridge=stake_bridge, tag="search_match")
                    return result

                combined_events = bet.get("combined_events")
                mise = float(bet.get("mise", 10))

                self._last_bridge_error = None
                self._selections_jouees = {}
                self._cote_jouee = None
                if combined_events:
                    log(f"[Stake/bridge] Mode MyMatch ({len(combined_events)} événements): {bet.get('combined_label', '')}", "info")
                    result["odds"] = bet.get("odds")
                    result["success"] = self._bridge_place_same_game_multi(
                        match_url, combined_events, mise, equipe_1, equipe_2, dry_run=dry_run,
                        equipe_1_resolved=equipe_1_resolved, equipe_2_resolved=equipe_2_resolved)
                else:
                    result["odds"] = self._bridge_get_odds(match_url, bet.get("selection", ""), sport, equipe_1, equipe_2,
                                                             equipe_1_resolved=equipe_1_resolved, equipe_2_resolved=equipe_2_resolved,
                                                             intitule=bet.get("intitule", ""))
                    if result["odds"] is None and bet.get('_known_odds'):
                        # Repli sur la cote déjà trouvée pendant la comparaison des
                        # bookmakers (cf. router.place_best_bet) -- cette 2e recherche
                        # de cote est indépendante (nouvelle navigation/recherche) et
                        # peut échouer sur un simple aléa de timing même quand le
                        # placement qui suit immédiatement réussit (constaté le
                        # 2026-11-10). Sans ce repli, AuxoTracker rejette le report
                        # (global_odds requis) malgré un pari réellement placé.
                        result["odds"] = bet['_known_odds']
                    result["success"] = self._bridge_place_bet(
                        match_url, bet.get("selection", ""), sport, mise, equipe_1, equipe_2, dry_run=dry_run,
                        equipe_1_resolved=equipe_1_resolved, equipe_2_resolved=equipe_2_resolved,
                        intitule=bet.get("intitule", ""))
                result["simulated"] = dry_run and result["success"]
                if self._selections_jouees:
                    result["selections_jouees"] = self._selections_jouees
                    result["odds"] = self._cote_jouee or result["odds"]
                if not result["success"]:
                    result["error"] = self._last_bridge_error or "placement_failed"
                    BetTrace.capture_failure(trace_dir, result["error"], bridge=stake_bridge, tag="place_bet")
            except Exception as e:
                result["error"] = str(e)
                log(f"[Stake/bridge] Erreur run: {e}", "error")
                BetTrace.capture_failure(trace_dir, e, bridge=stake_bridge, tag="exception")
            return result
        if dry_run:
            # Pas de simulation en fallback Selenium (pas de garde équivalente
            # testée) : on refuse plutôt que de risquer un vrai pari pendant
            # un test voulu sans risque.
            log("[Stake] ❌ dry-run demandé mais bridge extension non connecté — refus (pas de fallback Selenium en simulation)", "error")
            return {"bookmaker": self.name, "odds": None, "success": False,
                    "challenge_activated": False, "error": "dry_run_requires_bridge", "simulated": False}
        return self._run_sync_selenium(bet)

    def _fetch_odds_sync(self, bet: Dict) -> Dict:
        from Functions.Bookmakers.StakeBridge import is_connected as _stake_bridge_connected
        if _stake_bridge_connected():
            result = {"bookmaker": self.name, "odds": None, "match_url": None,
                      "challenge_activated": False, "error": None}
            try:
                equipe_1, equipe_2 = bet.get("equipe_1", ""), bet.get("equipe_2", "")
                sport = str(bet.get("sport", ""))
                match_url, equipe_1_resolved, equipe_2_resolved = self._bridge_search_match(equipe_1, equipe_2, sport)
                if not match_url:
                    result["error"] = "match_not_found"
                    return result
                result["match_url"] = match_url
                self._last_bridge_error = None
                result["odds"] = self._bridge_get_odds(match_url, bet.get("selection", ""), sport, equipe_1, equipe_2,
                                                         equipe_1_resolved=equipe_1_resolved, equipe_2_resolved=equipe_2_resolved,
                                                         intitule=bet.get("intitule", ""))
                if result["odds"] is None:
                    result["error"] = self._last_bridge_error
            except Exception as e:
                result["error"] = str(e)
                log(f"[Stake/bridge] Erreur fetch_odds: {e}", "error")
            return result
        return self._fetch_odds_sync_selenium(bet)

    def _run_sync_selenium(self, bet: Dict) -> Dict:
        result = {"bookmaker": self.name, "odds": None, "success": False,
                  "challenge_activated": False, "error": None}
        trace_dir = bet.get('trace_dir')
        driver = None
        try:
            driver = self._get_driver()
            if not driver:
                result["error"] = "driver_unavailable"
                return result
            if not self.is_logged_in(driver):
                result["error"] = "session_expired"
                log("[Stake] ❌ Session inactive", "error")
                BetTrace.capture_failure(trace_dir, "session_expired", driver=driver, tag="session_expired")
                return result
            match_url = self.search_match(driver, bet.get("equipe_1", ""), bet.get("equipe_2", ""),
                                          str(bet.get("sport", "")), bet.get("date", ""))
            if not match_url:
                result["error"] = "match_not_found"
                BetTrace.capture_failure(trace_dir, "match_not_found", driver=driver, tag="search_match")
                return result

            combined_events = bet.get("combined_events")
            mise = float(bet.get("mise", 10))

            if combined_events:
                # Pari combiné sur le même match → MyMatch Stake
                log(f"[Stake] Mode MyMatch ({len(combined_events)} événements): {bet.get('combined_label', '')}", "info")
                result["odds"] = bet.get("odds")
                success = self.place_same_game_multi(
                    driver, match_url, combined_events, mise,
                    equipe_1=bet.get("equipe_1", ""), equipe_2=bet.get("equipe_2", "")
                )
            else:
                odds = self.get_odds(driver, match_url, bet.get("selection", ""), bet.get("categorie", ""))
                result["odds"] = odds
                success = self.place_bet(driver, match_url, bet.get("selection", ""),
                                         bet.get("categorie", ""), mise)

            result["success"] = success
            if not success:
                result["error"] = "placement_failed"
                BetTrace.capture_failure(trace_dir, "placement_failed", driver=driver, tag="place_bet")
        except Exception as e:
            result["error"] = str(e)
            log(f"[Stake] Erreur run: {e}", "error")
            BetTrace.capture_failure(trace_dir, e, driver=driver, tag="exception")
        return result

    def _fetch_odds_sync_selenium(self, bet: Dict) -> Dict:
        result = {"bookmaker": self.name, "odds": None, "match_url": None,
                  "challenge_activated": False, "error": None}
        try:
            driver = self._get_driver()
            if not driver:
                result["error"] = "driver_unavailable"
                return result
            if not self.is_logged_in(driver):
                result["error"] = "session_expired"
                return result
            match_url = self.search_match(driver, bet.get("equipe_1", ""), bet.get("equipe_2", ""),
                                          str(bet.get("sport", "")), bet.get("date", ""))
            if not match_url:
                result["error"] = "match_not_found"
                return result
            result["match_url"] = match_url
            result["odds"] = self.get_odds(driver, match_url, bet.get("selection", ""), bet.get("categorie", ""))
        except Exception as e:
            result["error"] = str(e)
            log(f"[Stake] Erreur fetch_odds: {e}", "error")
        return result

    def get_challenges(self, driver=None) -> List[Dict]:
        return []

    def activate_challenge(self, driver=None, challenge: Dict = None) -> bool:
        return False

    def _match_challenge(self, bet: Dict, challenges: List[Dict]):
        return None


import re as _re_module
import unicodedata as _ud

# Le suffixe (sets?|jeux|games?) est OPTIONNEL (?: ... )? -- erreur constatée le
# 2026-11-12 : un vrai ticket avait selection='Handicap 2 (+4.5)' (sans suffixe,
# le mot "jeux" n'apparaissant que dans `intitule`: "...handicap +4.5 jeux"), ce
# qui faisait échouer ce match -- `_match_table_market` retombait sur la
# recherche par label classique, qui ne trouve jamais ce type de marché (la
# valeur du handicap n'est pas dans le texte du bouton, cf. docstring de
# _match_table_market). Quand le suffixe est absent de `selection`, on le
# déduit depuis `intitule` (passé séparément, cf. appel plus bas).
_SET_GAME_HANDICAP_RE = _re_module.compile(
    r'^([12])\s*handicap\s*\(\s*([+-]?)\s*(\d+(?:[.,]\d+)?)\s*\)(?:\s*(sets?|jeux|games?))?$'
)
# Même motif, ordre "Handicap {1|2} (...)" (mot 'handicap' en premier) -- repli
# tolérant si l'IA inverse l'ordre malgré la règle de format (constaté le
# 2026-11-12 : 'Handicap 2 (+4.5)' au lieu de '2 Handicap (+4.5) Jeux'). Mieux
# vaut reconnaître les deux ordres que dépendre uniquement de la conformité du
# prompt, déjà régulièrement prise en défaut cette session.
_SET_GAME_HANDICAP_REVERSED_RE = _re_module.compile(
    r'^handicap\s*([12])\s*\(\s*([+-]?)\s*(\d+(?:[.,]\d+)?)\s*\)(?:\s*(sets?|jeux|games?))?$'
)
_TOTAL_OVERALL_RE = _re_module.compile(r'^(?:total\s+)?(plus|moins)\s+de\s+(\d+(?:[.,]\d+)?)$')
_TOTAL_INDIVIDUEL_RE = _re_module.compile(r'^total\s+individuel\s+([12])\s+(plus|moins)\s+de\s+(\d+(?:[.,]\d+)?)$')
# "{Joueur} - Oui" : pivot IA pour "buteur à tout moment" (cf. getTextFromImageGPT.py,
# règle "Buteur à tout moment"). Volontairement pas de pendant "- Non" (pas d'équivalent
# naturel côté marché "Buts du joueur" à seuils 1+/2+/3+).
_PLAYER_SCORER_RE = _re_module.compile(r'^(.+?)\s*-\s*oui$', _re_module.IGNORECASE)

# "{Joueur} - Plus de/Moins de {valeur}" : props joueur (basketball
# "Statistiques des joueurs", ex: "Shai Gilgeous-Alexander - Plus de 39.5" pour
# "points + rebonds + passes") -- découvert le 2026-11-02 sur un vrai ticket
# Auxo1XBOT (NBA). Contrairement à Total Asiatique (table multi-lignes, valeur
# dans le texte du bouton), ces marchés n'ont qu'UNE ligne par catégorie de
# stat, sans valeur dans le bouton -- il faut d'abord identifier LA bonne
# catégorie (Points / Points + Rebonds / Tirs à trois points réussis / Passes
# décisives / etc.), absente de `selection` (juste "Plus de 39.5") mais
# présente dans `intitule` ("... plus de 39.5 points rebonds passes").
_PLAYER_STAT_RE = _re_module.compile(r'^(.+?)\s*-\s*(plus|moins)\s+de\s+(\d+(?:[.,]\d+)?)$', _re_module.IGNORECASE)

# Mots vides à ignorer lors de l'extraction des tokens de stat -- ni le choix
# d'un dictionnaire de traduction FR->EN des noms de stats (Stake mélange les
# langues selon le marché : "Rebounds" seul mais "Points + Rebonds" en combiné,
# "Passes décisives" seul mais "Assists" en combiné -- pas de règle fiable,
# cf. essais ratés le 2026-11-02), ni une liste de stats explicite (jamais
# exhaustive) : les tokens bruts de `intitule` sont comparés en JS par
# recouvrement de mots contre les VRAIS en-têtes de marché disponibles pour CE
# joueur sur la page -- fonctionne quel que soit le vocabulaire exact tant que
# l'IA et Stake décrivent la même stat avec des mots globalement proches.
_STAT_STOPWORDS = {'de', 'du', 'des', 'le', 'la', 'les', 'un', 'une', 'et', 'a', 'sur', 'pour', 'dans', 'au', 'aux'}


def _extract_stat_tokens(intitule: str) -> List[str]:
    """Extrait les mots significatifs de la partie de `intitule` qui décrit la
    stat (après la valeur numérique du seuil), accents normalisés, mots vides
    filtrés -- comparés en JS par recouvrement de mots contre les en-têtes
    réellement présents dans la section du joueur (pas de traduction figée)."""
    low = (intitule or "").lower()
    m = _re_module.search(r'\d+(?:[.,]\d+)?\s*(.*)$', low)
    tail = m.group(1) if m else low
    ascii_tail = _ud.normalize('NFKD', tail).encode('ascii', 'ignore').decode('ascii')
    words = _re_module.findall(r'[a-z]+', ascii_tail)
    return [w for w in words if w not in _STAT_STOPWORDS and len(w) > 1]

# sport_id -> (intitulé Stake du Total global, suffixe du Total par joueur/équipe).
# Seuls les sports vérifiés manuellement sont listés -- un sport absent retombe
# sur la recherche par label classique (_match_table_market retourne None).
_TOTAL_HEADINGS = {
    "2": ("Total jeux", "total jeux"),       # tennis (jeux)
    "3": ("Total Asiatique", "total"),       # football (buts) -- vérifié 2026-10-30
    "4": ("Total (prolongations incluses)", "total"),  # basketball (points) -- vérifié 2026-11-05
    # Par équipe : "{Équipe} total (prolongations incluses)" (même structure que
    # football, substring "total" suffit) -- constaté sur Boston Celtics @
    # Milwaukee Bucks (avant-match, onglet "Marchés" > "Populaire").
}


def _fmt_line(value) -> str:
    return f"{float(value):g}"


def _selection_jouee(selection: str, market: Optional[Dict], line) -> Optional[str]:
    """Sélection réécrite au seuil réellement joué, ou None si c'est celui du ticket
    (cf. stake.js _pickLineOutcome : seuil suspendu -> +1, sinon -1)."""
    if not market or line is None or abs(float(line) - float(market["handicapValue"])) < 0.01:
        return None
    wanted = float(market["handicapValue"])
    for m in reversed(list(_re_module.finditer(r"\d+(?:[.,]\d+)?", selection))):
        if abs(float(m.group(0).replace(",", ".")) - wanted) < 0.01:
            return selection[:m.start()] + _fmt_line(line) + selection[m.end():]
    return f"{selection} (seuil joué : {_fmt_line(line)})"


def _pari_indisponible(selection: str, market: Dict) -> str:
    v = float(market["handicapValue"])
    essais = ", ".join(_fmt_line(x) for x in (v, v + 1, v - 1) if x > 0)
    return f"pari plus disponible sur Stake : {selection} (seuils essayés : {essais})"


def _match_table_market(selection: str, sport_id: str, equipe_1: str = "", equipe_2: str = "", intitule: str = ""):
    """Détecte une sélection correspondant à un marché Stake affiché en table à 2
    colonnes (Handicap de sets/jeux, Total de jeux global ou par joueur) -- ces
    marchés n'ont jamais le nom de la colonne dans le texte du bouton, la
    recherche par label classique (clickOutcomeByLabel) ne peut donc pas les
    trouver (cf. stake.js _findTableMarketButton). Retourne un dict prêt à
    envoyer au bridge ({marketLabel|marketSubstrings, targetName, handicapValue})
    ou None si la sélection ne correspond à aucun de ces formats.

    Les marchés "Total" (sans mention sets/jeux) ont des intitulés Stake qui
    varient par sport (tennis: "Total jeux" / "{joueur} total jeux" ; football:
    "Total Asiatique" / "{équipe} total" -- constaté le 2026-10-30 sur un match
    Ligue 1, même structure table-à-2-colonnes que le tennis) -- TOTAL_HEADINGS
    couvre les sports vérifiés ; un sport absent de ce dict retombe sur la
    recherche par label classique (comportement inchangé).
    """
    s = (selection or "").strip().lower()
    # Même garde que _build_search_variants -- equipe_1/equipe_2 peuvent arriver
    # à None malgré leur défaut "" dans la signature (cf. commentaire là-bas).
    equipe_1 = equipe_1 or ""
    equipe_2 = equipe_2 or ""

    m = _SET_GAME_HANDICAP_RE.match(s) or _SET_GAME_HANDICAP_REVERSED_RE.match(s)
    if m:
        team_idx = int(m.group(1))
        sign = -1 if m.group(2) == '-' else 1
        value = sign * float(m.group(3).replace(',', '.'))
        unit = m.group(4)
        if not unit:
            # Suffixe absent de `selection` (cf. commentaire sur la regex) --
            # déduit depuis `intitule`, qui le mentionne même quand `selection`
            # ne le fait pas. Repli sur "jeux" si ambigu : les handicaps de SETS
            # ont des valeurs typiques ±1.5/±2.5 (1 ou 2 sets d'écart max), alors
            # que "jeux" couvre toute valeur plus large -- un défaut "jeux" est
            # donc le choix le plus sûr pour une valeur inconnue/atypique.
            intitule_low = (intitule or "").lower()
            unit = "set" if "set" in intitule_low else "jeux"
        market_label = "Set handicap" if unit.startswith("set") else "Jeux handicap"
        target_name = equipe_1 if team_idx == 1 else equipe_2
        return {'marketLabel': market_label, 'targetName': target_name, 'handicapValue': value}

    m = _PLAYER_STAT_RE.match(s)
    if m:
        player_name = m.group(1).strip()
        target_name = "Plus de" if m.group(2).lower() == "plus" else "Moins de"
        value = float(m.group(3).replace(',', '.'))
        stat_tokens = _extract_stat_tokens(intitule)
        player_words = player_name.split()
        # "Jr."/"III" ne sont pas le nom de famille
        while len(player_words) > 1 and player_words[-1].lower().strip('.') in ('jr', 'sr', 'ii', 'iii', 'iv'):
            player_words.pop()
        # Dernier mot (nom de famille) : suffisant pour matcher l'en-tête
        # joueur affiché par Stake (ex: "Shai Gilgeous-Alexander (PG)"), plus
        # robuste qu'exiger le nom complet si une variante d'accent/tiret diffère.
        player_last = player_words[-1] if player_words else player_name
        if player_last and stat_tokens:
            return {
                'statTokens': stat_tokens,
                'playerSubstrings': [player_last],
                'playerFirst': player_words[0] if len(player_words) > 1 else '',
                'targetName': target_name,
                'handicapValue': value,
            }
        # Pas de mot-clé de stat reconnu dans intitule (ex: intitule absent --
        # jambes de combiné SGM qui n'en portent pas individuellement) -- repli
        # sur la recherche par label classique plutôt que de deviner.

    headings = _TOTAL_HEADINGS.get(sport_id)
    if not headings:
        return None
    overall_label, per_player_suffix = headings

    m = _TOTAL_OVERALL_RE.match(s)
    if m:
        target_name = "Plus de" if m.group(1) == "plus" else "Moins de"
        value = float(m.group(2).replace(',', '.'))
        return {'marketLabel': overall_label, 'targetName': target_name, 'handicapValue': value}

    m = _TOTAL_INDIVIDUEL_RE.match(s)
    if m:
        team_idx = int(m.group(1))
        player_name = equipe_1 if team_idx == 1 else equipe_2
        first_word = (player_name or "").strip().split(" ")[0]
        target_name = "Plus de" if m.group(2) == "plus" else "Moins de"
        value = float(m.group(3).replace(',', '.'))
        if not first_word:
            return None
        return {'marketSubstrings': [first_word, per_player_suffix], 'targetName': target_name, 'handicapValue': value}

    return None


def _detect_sport_from_url(url: str) -> str:
    url = url.lower()
    if "tennis" in url:
        return "2"
    if "soccer" in url or "football" in url:
        return "3"
    if "basketball" in url:
        return "4"
    if "rugby" in url:
        return "5"
    return "3"
