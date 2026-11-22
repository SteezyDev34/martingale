"""
Dashboard de monitoring (+ contrôle) pour les bots martingale — outil séparé, lecture
seule sur l'état (ne modifie rien), sauf les boutons Play/Stop de l'onglet Scripts qui
lancent/arrêtent explicitement un process à la demande de l'utilisateur.

Sources de données :
  - redis_fallback.sqlite (tables running/perte/gain/match_score)
  - DataFiles/matches.db (table matches_todo)
  - SCRIPTS_*/*-N.py (scripts de lancement des bots)

Les boutons ▶ ouvrent chaque script dans une fenêtre Terminal.app native (la commande
exacte est affichée sous chaque script) — les logs et les prompts interactifs
(input()) vivent dans ce terminal externe, pas dans le dashboard.

Lancement : python dashboard.py
Raccourcis : o = vue d'ensemble, s = scripts, r = rafraîchir, ctrl+q = quitter
"""
import json
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import threading
import time

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import (
    Header, Footer, Static, DataTable, Button, Input,
    TabbedContent, TabPane,
)

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
MATCHES_DB = os.path.join(PROJECT_DIR, "DataFiles", "matches.db")
REDIS_DB = os.path.join(PROJECT_DIR, "redis_fallback.sqlite")
LOGS_DIR = os.path.join(PROJECT_DIR, "Logs")
VENV_PYTHON = os.path.join(PROJECT_DIR, "venv", "bin", "python")
if not os.path.exists(VENV_PYTHON):
    # venv Windows (créé via Scripts/, sans bin/) : on bascule sur le venv WSL à côté
    VENV_PYTHON = os.path.join(PROJECT_DIR, "venv_wsl", "bin", "python")

# Pour l'instant on ne pilote que ces process depuis le dashboard (pas les
# 36 scripts de lancement) : 1530A (bridge 1xBet), 456P (représenté par 4P6P-1,
# cf. choix utilisateur — il n'y a pas de fichier "456P-1.py" unique, la famille
# 456P étant répartie sur plusieurs dossiers SCRIPTS_*), 15V1/15V2 (deux process
# Chrome séparés — favori/non-favori du match, cf. config.VALID_SCRIPTTYPES_15V1/
# 15V2 et compute_script_types_from_match_data, ajoutés le 2026-10-28), 153040
# (marchés "Score du jeu. Après 3/4 points.", ajouté le 2026-11-14) et le
# Watcher Telegram (SCRIPTS_WATCH/main-1.py — pas une famille de scriptType
# martingale, n'a donc pas d'entrée dans FAMILY_SCRIPTTYPES ci-dessous : son
# statut n'affiche que le pid, pas d'infos de match en cours).
FIXED_LAUNCHERS = [
    (os.path.join(PROJECT_DIR, "SCRIPTS_1530A", "1530A-1.py"), "1530A"),
    (os.path.join(PROJECT_DIR, "SCRIPTS_1530A", "1530A-2.py"), "1530A-2"),
    (os.path.join(PROJECT_DIR, "SCRIPTS_4P6P", "4P6P-1.py"), "456P"),
    (os.path.join(PROJECT_DIR, "SCRIPTS_4P6P", "4P6P-2.py"), "456P-2"),
    (os.path.join(PROJECT_DIR, "SCRIPTS_15V1", "15V1-1.py"), "15V1"),
    (os.path.join(PROJECT_DIR, "SCRIPTS_15V1", "15V1-2.py"), "15V1-2"),
    (os.path.join(PROJECT_DIR, "SCRIPTS_15V2", "15V2-1.py"), "15V2"),
    (os.path.join(PROJECT_DIR, "SCRIPTS_15V2", "15V2-2.py"), "15V2-2"),
    (os.path.join(PROJECT_DIR, "SCRIPTS_153040", "153040-1.py"), "153040"),
    (os.path.join(PROJECT_DIR, "SCRIPTS_WATCH", "main-1.py"), "Watcher"),
    (os.path.join(PROJECT_DIR, "SCRIPTS_WATCH", "process_bets_loop.py"), "Placement paris"),
]

# ScriptTypes gérés par chaque famille de bot (cf. config.VALID_SCRIPTTYPES_1530A/
# 456P/15V1/15V2 dans le bot lui-même) — dupliqué ici pour ne pas importer tout
# le module config.py (effets de bord au chargement) juste pour ces constantes.
FAMILY_SCRIPTTYPES = {
    "1530A": {"150", "015", "030", "300", "15A", "30A"},
    "456P": {"40A", "4015", "4030", "400", "4P", "5P", "6P", "BREAK", "HOLD"},
    "15V1": {"15V1"},
    "15V2": {"15V2"},
    "153040": {"3P400", "3P3015", "3P1530", "3P040", "AT4015", "AT1540"},
}

# API distante de la liste des matchs (= config.api_url, dupliqué pour la même raison).
API_URL = "http://auxobetbot.sc2vagr6376.universe.wf"


def _connect(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)


def _sanitize_id(text):
    """Rend une chaîne compatible avec les id de widgets Textual (lettres/chiffres/_/-)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", text)


def get_running_matches():
    """
    Retourne {matchname: [scriptTypes actifs]} pour TOUS les matchs actuellement en
    cours (is_running=1) — plusieurs bots (1530A, 456P, ...) peuvent tourner en
    parallèle sur des matchs différents en même temps.
    """
    result = {}
    try:
        conn = _connect(REDIS_DB)
        rows = conn.execute(
            "SELECT script_type, matchname FROM running WHERE is_running=1 AND matchname != ''"
        ).fetchall()
        conn.close()
        for st, matchname in rows:
            result.setdefault(matchname, []).append(st)
    except Exception:
        pass
    return result


def get_match_info(matchname, bot_family=None):
    """
    bot_family (optionnel) : 1530A et 456P ont chacun leur propre ligne pour le
    même match_id depuis la correction du bug de partage de matches_todo (une
    famille qui engageait un match supprimait la ligne de l'autre) -- sans ce
    filtre, la ligne retournée est arbitraire quand les deux existent.
    """
    try:
        conn = _connect(MATCHES_DB)
        if bot_family:
            row = conn.execute(
                "SELECT players, league, script_types FROM matches_todo WHERE match_id = ? AND bot_family = ?",
                (matchname, bot_family)
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT players, league, script_types FROM matches_todo WHERE match_id = ?",
                (matchname,)
            ).fetchone()
        conn.close()
        return row
    except Exception:
        return None


def _infer_bot_family(scripttypes):
    """Déduit 1530A/456P à partir d'une liste de scriptTypes actifs (None si mixte/inconnu)."""
    families = {fam for fam, sts in FAMILY_SCRIPTTYPES.items() if sts & set(scripttypes or [])}
    return families.pop() if len(families) == 1 else None


def get_live_score(matchname):
    try:
        conn = _connect(REDIS_DB)
        row = conn.execute(
            "SELECT score, set_actuel, jeu_actuel FROM match_score WHERE matchname = ?",
            (matchname,)
        ).fetchone()
        conn.close()
        return row
    except Exception:
        return None


def get_perte_gain(matchname, scripttypes):
    perte = {}
    gain = 0.0
    try:
        conn = _connect(REDIS_DB)
        for st in scripttypes:
            row = conn.execute(
                "SELECT loss FROM perte WHERE script_type=? AND matchname=?", (st, matchname)
            ).fetchone()
            perte[st] = row[0] if row else 0.0
        # La table 'gain' est en réalité indexée par matchname malgré le nom de colonne.
        row = conn.execute("SELECT gain FROM gain WHERE script_type=?", (matchname,)).fetchone()
        gain = row[0] if row else 0.0
        conn.close()
    except Exception:
        pass
    return perte, gain


def get_last_validated_bet(scripttypes):
    """
    Dernière mise placée, la plus récente parmi les fichiers <scriptType>_validated_bets.json
    des scriptTypes actifs donnés (écrits par ValidationDuParis.py à chaque pari placé).
    """
    last_bet = None
    last_ts = ""
    for st in scripttypes:
        json_path = os.path.join(PROJECT_DIR, f"{st}_validated_bets.json")
        if not os.path.isfile(json_path):
            continue
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                bets = json.load(f)
        except Exception:
            continue
        if not bets:
            continue
        b = bets[-1]
        ts = b.get("timestamp") or ""
        if ts >= last_ts:
            last_ts = ts
            last_bet = {**b, "scriptType": st}
    return last_bet


def get_family_live_info(label):
    """
    Infos en direct pour la famille de bot (1530A/456P) : match en cours, set/jeu,
    perte totale et gain total cumulés sur les scriptTypes actifs, dernière mise
    (via get_last_validated_bet). Retourne None si rien n'est en cours pour cette
    famille.
    """
    scripttypes_family = FAMILY_SCRIPTTYPES.get(label, set())
    if not scripttypes_family:
        return None
    try:
        conn = _connect(REDIS_DB)
        rows = conn.execute(
            "SELECT script_type, matchname FROM running WHERE is_running=1 AND matchname != ''"
        ).fetchall()
        active = [(st, mn) for st, mn in rows if st in scripttypes_family]
        if not active:
            conn.close()
            return None
        matchname = active[0][1]
        active_sts = [st for st, mn in active if mn == matchname]
        perte_total = 0.0
        for st in active_sts:
            row = conn.execute(
                "SELECT loss FROM perte WHERE script_type=? AND matchname=?", (st, matchname)
            ).fetchone()
            if row:
                perte_total += row[0]
        gain_row = conn.execute("SELECT gain FROM gain WHERE script_type=?", (matchname,)).fetchone()
        gain = gain_row[0] if gain_row else 0.0
        score_row = conn.execute(
            "SELECT score, set_actuel, jeu_actuel FROM match_score WHERE matchname=?", (matchname,)
        ).fetchone()
        conn.close()
    except Exception:
        return None
    return {
        "matchname": matchname,
        "scripttypes": active_sts,
        "score": score_row[0] if score_row else "-",
        "set": score_row[1] if score_row else "-",
        "jeu": score_row[2] if score_row else "-",
        "perte": perte_total,
        "gain": gain,
        "last_bet": get_last_validated_bet(active_sts),
    }


def get_matches_todo(limit=20):
    try:
        conn = _connect(MATCHES_DB)
        # Trié par proximité du coup d'envoi, pas par date d'ajout : avec le
        # classement qui tourne en continu, un match ajouté tôt mais démarrant
        # plus tard que d'autres se faisait repousser hors des `limit` lignes
        # affichées dès que d'autres matchs étaient ajoutés après lui, alors
        # qu'il restait parfaitement éligible (cf. Carlos Alcaraz le 2026-11-06
        # : ajouté à 13h01 pour un match à 21h, invisible derrière 62 matchs
        # ajoutés ensuite). Les matchs à venir passent en premier (le plus
        # proche d'abord) ; les matchs dont l'heure est déjà dépassée (jamais
        # engagés/nettoyés) suivent, le plus récent d'abord, plutôt que d'être
        # masqués silencieusement.
        rows = conn.execute(
            """
            SELECT match_id, players, league, script_types, match_date FROM matches_todo
            ORDER BY
                (match_date >= datetime('now', 'localtime')) DESC,
                CASE WHEN match_date >= datetime('now', 'localtime') THEN match_date END ASC,
                CASE WHEN match_date <  datetime('now', 'localtime') THEN match_date END DESC
            LIMIT ?
            """,
            (limit,)
        ).fetchall()
        conn.close()
        return rows
    except Exception:
        return []


def get_matches_todo_count():
    """
    Total réel de matches_todo, sans la limite d'affichage (get_matches_todo
    plafonne à limit=20 pour la table -- depuis la suppression du plafond
    max_matches=30 côté classement, ScriptRechercheDeMatch.py, il peut y avoir
    bien plus de 20 matchs en attente et la table n'en montrerait qu'une partie
    sans ce compteur séparé).
    """
    try:
        conn = _connect(MATCHES_DB)
        count = conn.execute("SELECT COUNT(*) FROM matches_todo").fetchone()[0]
        conn.close()
        return count
    except Exception:
        return 0


def get_match_history(limit=200):
    """
    Récap des gains par scriptType pour les matchs terminés (cf.
    Functions_431a.py::record_match_history, appelé juste avant la remise à zéro de
    config.global_match_win). Une ligne par (match, scriptType).
    """
    try:
        conn = _connect(MATCHES_DB)
        rows = conn.execute(
            "SELECT match_id, script_type, gain, finished_at FROM matches_history "
            "ORDER BY finished_at DESC LIMIT ?",
            (limit,)
        ).fetchall()
        conn.close()
        return rows
    except Exception:
        return []


def get_account_balance():
    """
    Dernier solde 1xBet connu (valeur, âge en secondes), publié par n'importe quel bot
    dès qu'il tombe dessus sur sa page (cf. RedisIPC.set_account_balance / getState().
    balance côté 1xbet.js). (None, None) si jamais publié.
    """
    try:
        conn = _connect(REDIS_DB)
        row = conn.execute("SELECT value FROM settings WHERE key='account_balance'").fetchone()
        conn.close()
        if row is None:
            return None, None
        data = json.loads(row[0])
        return data.get('value'), time.time() - data.get('ts', 0)
    except Exception:
        return None, None


def get_current_losses():
    """
    État actuel de la table `perte` (redis_fallback.sqlite) : une ligne par scriptType
    avec une perte en cours (loss > 0), triée par perte décroissante -- vue d'ensemble de
    ce qui est potentiellement empruntable via RedisIPC.deduct_largest().
    """
    try:
        conn = _connect(REDIS_DB)
        rows = conn.execute(
            "SELECT script_type, loss, matchname FROM perte WHERE loss > 0 ORDER BY loss DESC"
        ).fetchall()
        conn.close()
        return rows
    except Exception:
        return []


def get_perte_mouvements(limit=100):
    """
    Historique des emprunts de perte entre scriptTypes (cf. RedisIPC.deduct_largest /
    _record_perte_mouvement) -- qui a emprunté combien, à qui, et où en est la perte
    source après coup. Jusqu'ici cette info n'existait que dans les logs texte de
    chaque script, impossible de la voir d'un coup d'œil (demandé le 2026-11-20).
    """
    try:
        conn = _connect(REDIS_DB)
        rows = conn.execute(
            "SELECT timestamp, borrower_script_type, borrower_matchname, source_script_type, "
            "source_matchname, perte_avant, deduit, reste FROM perte_mouvements "
            "ORDER BY timestamp DESC LIMIT ?",
            (limit,)
        ).fetchall()
        conn.close()
        return rows
    except Exception:
        return []


def clear_matches_todo():
    """
    Vide entièrement la table matches_todo locale et retourne les match_id supprimés
    (action destructive, appelée après confirmation). None en cas d'erreur.
    """
    try:
        conn = sqlite3.connect(MATCHES_DB)
        ids = [r[0] for r in conn.execute("SELECT match_id FROM matches_todo").fetchall()]
        conn.execute("DELETE FROM matches_todo")
        conn.commit()
        conn.close()
        return ids
    except Exception:
        return None


def purge_remote_matches_todo(local_ids):
    """
    Supprime côté distant (API matchlist, cf. MatchManager.remove_match_todo) les matchs
    locaux qu'on vient de vider + tous les matchs distants dont la date est passée.
    Sans ça, le bouton "Vider matches_todo" ne vidait que le local et la liste distante
    grossissait indéfiniment. Retourne (nb supprimés, nb échecs).
    """
    import requests
    from datetime import datetime

    headers = {"User-Agent": "Mozilla/5.0"}
    ids = set(local_ids or [])
    today = datetime.now().strftime("%Y-%m-%d")
    try:
        resp = requests.get(f"{API_URL}/matchlist/get.php", headers=headers, timeout=10)
        for m in resp.json().get("data", []):
            if m.get("match_id") and (m.get("match_date") or "")[:10] < today:
                ids.add(m["match_id"])
    except Exception:
        pass
    ok = ko = 0
    for match_id in ids:
        try:
            # delete.php répond toujours {"status":"error"} (warning PHP) alors que la
            # suppression a lieu : seul le code HTTP est fiable.
            r = requests.get(
                f"{API_URL}/matchlist/delete.php", params={"match_id": match_id},
                headers=headers, timeout=10,
            )
            if r.status_code == 200:
                ok += 1
            else:
                ko += 1
        except Exception:
            ko += 1
    return ok, ko


def _settings_conn():
    conn = sqlite3.connect(REDIS_DB, timeout=5)
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return conn


def get_dev_mode(default=True):
    """Lit config.devMode (table settings) — même mécanisme que Functions/RedisIPC.get_dev_mode."""
    try:
        conn = _settings_conn()
        row = conn.execute("SELECT value FROM settings WHERE key='devMode'").fetchone()
        conn.close()
        if row is None:
            return default
        return row[0] == "1"
    except Exception:
        return default


def set_dev_mode(value):
    """
    Écrit devMode dans redis_fallback.sqlite. Les bots déjà lancés (1530A/456P) le
    relisent sous 2s (cf. config.refresh_dev_mode, appelé à chaque config.log()) —
    pas besoin de les redémarrer pour que le changement prenne effet.
    """
    try:
        conn = _settings_conn()
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('devMode', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("1" if value else "0",)
        )
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def clear_running_table():
    """
    Remet à 0 tous les 'is_running' de la table running (redis_fallback.sqlite). Sert
    à débloquer un état incohérent après un crash/kill du bot : la table reste à 1
    alors qu'aucun match n'est réellement en cours, ce qui fait croire au dashboard
    (et au bot au redémarrage) qu'un match est encore actif.
    """
    try:
        conn = sqlite3.connect(REDIS_DB)
        conn.execute("UPDATE running SET is_running = 0")
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def get_running_matchnames():
    """
    Liste les matchs distincts actuellement marqués 'en cours' (is_running=1) dans la
    table running, tous scriptTypes/familles confondus — sert à cibler l'annulation
    d'une reprise sur UN match précis plutôt que de vider toute la table.
    """
    try:
        conn = sqlite3.connect(REDIS_DB)
        rows = conn.execute(
            "SELECT DISTINCT matchname FROM running WHERE is_running = 1 AND matchname != '' ORDER BY matchname"
        ).fetchall()
        conn.close()
        return [r[0] for r in rows]
    except Exception:
        return []


def clear_running_match(matchname):
    """
    Remet à 0 'is_running' uniquement pour les lignes de la table running portant ce
    matchname précis — au prochain cycle de recherche, RedisIPC.get_interrupted_match()
    ne trouve plus ce match et le script repart sur une recherche normale au lieu de
    le reprendre, sans affecter les autres matchs/familles éventuellement en cours.
    """
    try:
        conn = sqlite3.connect(REDIS_DB)
        conn.execute("UPDATE running SET is_running = 0 WHERE matchname = ?", (matchname,))
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False




def launcher_pid(path):
    """Retourne le PID (str) si ce script tourne actuellement, sinon None."""
    try:
        out = subprocess.run(["pgrep", "-f", path], capture_output=True, text=True)
        pids = [p for p in out.stdout.split() if p.strip()]
        return pids[0] if pids else None
    except Exception:
        return None


def build_launch_command(path):
    """Commande affichée et exécutée pour lancer ce script dans le terminal natif."""
    return f"cd {shlex.quote(PROJECT_DIR)} && {shlex.quote(VENV_PYTHON)} {shlex.quote(path)}"


def _applescript_quote(text):
    return text.replace("\\", "\\\\").replace('"', '\\"')


def start_launcher(path):
    """
    Ouvre une fenêtre du Terminal natif de l'utilisateur (Terminal.app) et y lance le
    script -- demandé le 2026-11-19 pour avoir un vrai terminal interactif (couleurs,
    prompts input() natifs) au lieu de la capture pty interne du dashboard, qui
    nécessitait une zone de saisie/log dédiée par script directement dans l'UI.
    """
    cmd = build_launch_command(path)
    script = (
        'tell application "Terminal"\n'
        f'    do script "{_applescript_quote(cmd)}"\n'
        "    activate\n"
        "end tell"
    )
    try:
        subprocess.run(["osascript", "-e", script], check=True, capture_output=True)
        return True
    except Exception:
        return False


def stop_launcher(path):
    """
    Arrête le script s'il tourne (SIGTERM). Lancé dans son propre onglet Terminal
    (start_new_session via le shell du Terminal) : il faut cibler tout le groupe de
    process (pgid) pour être sûr d'atteindre le vrai bot Python, pas juste le shell
    parent qui l'a lancé.
    """
    pid = launcher_pid(path)
    if not pid:
        return False
    try:
        os.killpg(os.getpgid(int(pid)), signal.SIGTERM)
        return True
    except Exception:
        try:
            os.kill(int(pid), signal.SIGTERM)
            return True
        except Exception:
            return False


def _render_match_block(matchname, scripttypes):
    """Construit le texte (avec markup Rich) d'un panneau de match, couleur selon le gain."""
    info = get_match_info(matchname, bot_family=_infer_bot_family(scripttypes))
    score_row = get_live_score(matchname)
    perte, gain = get_perte_gain(matchname, scripttypes)
    gain_color = "green" if gain >= 0 else "red"

    lines = [f"[b]{matchname}[/b]"]
    if info:
        players, league, all_st = info
        lines.append(f"{players} — {league}")
        lines.append(f"ScriptTypes classés : {all_st}")
    else:
        # Normal : un match engagé est retiré de matches_todo (cf. Functions_431a/456P,
        # remove_match_todo juste après add_match).
        lines.append("[dim](match engagé : retiré de matches_todo)[/dim]")
    if score_row:
        score, set_a, jeu_a = score_row
        lines.append(f"Score : [b]{score}[/b]  (set {set_a}, jeu {jeu_a})")
    lines.append("")
    lines.append(f"ScriptTypes actifs : {', '.join(scripttypes) or '-'}")
    for st in scripttypes:
        p = perte.get(st, 0.0)
        p_color = "yellow" if p > 0 else "dim"
        lines.append(f"  {st} — perte en cours : [{p_color}]{p:.2f}€[/{p_color}]")
    lines.append("")
    lines.append(f"[b {gain_color}]Gain net cumulé (match) : {gain:.2f}€[/b {gain_color}]")
    return "\n".join(lines)


class ConfirmScreen(ModalScreen[bool]):
    """Boîte de dialogue de confirmation générique pour une action destructive."""

    CSS = """
    ConfirmScreen {
        align: center middle;
    }
    #dialog {
        width: 60;
        height: auto;
        border: thick $error 80%;
        background: $surface;
        padding: 1 2;
    }
    #dialog Static {
        width: 100%;
        content-align: center middle;
        margin-bottom: 1;
    }
    #dialog Horizontal {
        align: center middle;
        height: auto;
    }
    #dialog Button {
        margin: 0 1;
    }
    """

    def __init__(self, message: str):
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(self._message)
            with Horizontal():
                yield Button("Oui, confirmer", id="confirm_yes", variant="error")
                yield Button("Annuler", id="confirm_no", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm_yes")


class SelectMatchScreen(ModalScreen):
    """Liste les matchs actuellement 'en cours' pour en choisir un à annuler (reprise)."""

    CSS = """
    SelectMatchScreen {
        align: center middle;
    }
    #dialog {
        width: 70;
        height: auto;
        max-height: 20;
        border: thick $warning 80%;
        background: $surface;
        padding: 1 2;
    }
    #dialog Static {
        width: 100%;
        content-align: center middle;
        margin-bottom: 1;
    }
    #dialog Button {
        width: 100%;
        margin-bottom: 1;
    }
    """

    def __init__(self, matchnames):
        super().__init__()
        self._matchnames = matchnames

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static("Annuler la reprise de quel match ?")
            for matchname in self._matchnames:
                yield Button(matchname, id=f"pick_{self._matchnames.index(matchname)}", variant="warning")
            yield Button("Annuler", id="pick_cancel", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "pick_cancel" or not button_id.startswith("pick_"):
            self.dismiss(None)
            return
        try:
            idx = int(button_id.split("_", 1)[1])
        except ValueError:
            self.dismiss(None)
            return
        self.dismiss(self._matchnames[idx])


class Dashboard(App):
    BINDINGS = [
        ("o", "goto_tab('tab_overview')", "Vue d'ensemble"),
        ("h", "goto_tab('tab_history')", "Historique"),
        ("p", "goto_tab('tab_losses')", "Pertes"),
        ("m", "goto_tab('tab_mouvements')", "Mouvements"),
        ("r", "manual_refresh", "Rafraîchir"),
        ("ctrl+q", "quit", "Quitter"),
    ]

    CSS = """
    TabbedContent {
        height: 1fr;
    }
    TabPane {
        height: 1fr;
    }
    #top {
        height: 1fr;
    }
    #queue_panel {
        width: 1fr;
        border: round cyan;
    }
    #logs_tabs {
        height: 3fr;
        border: round white;
    }
    #scripts_panel {
        height: 1fr;
    }
    .match_content {
        padding: 1;
        border: round green;
    }
    .script_row {
        height: 1;
        align: left middle;
        margin-bottom: 1;
    }
    .button_row {
        height: 3;
    }
    .button_row Button {
        margin-right: 1;
    }
    #toggle_devmode {
        /* Largeur fixe : "devMode: ON"/"devMode: OFF" ont une longueur différente --
           sans ça le bouton change de taille au toggle et décale les autres boutons
           de la rangée, faisant rater le clic suivant au même endroit à l'écran
           (bug rapporté le 2026-10-17, reproduit via Pilot.click : 2e clic sans effet). */
        width: 16;
    }
    .log_cmd {
        height: auto;
        margin: 1 0;
        padding: 1;
        background: $surface;
    }
    .account_balance {
        height: 1;
        padding: 0 1;
        background: $surface;
        content-align: right middle;
        text-style: bold;
    }
    .toggle_icon {
        width: 3;
        min-width: 3;
        height: 1;
        border: none;
        background: transparent;
        padding: 0;
        content-align: center middle;
        text-style: bold;
    }
    .toggle_icon:hover {
        background: $surface;
    }
    """

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("", id="account_balance", classes="account_balance")
        with TabbedContent():
            with TabPane("Vue d'ensemble", id="tab_overview"):
                yield Static("", id="queue_count")
                with Horizontal(id="top"):
                    yield DataTable(id="queue_panel")
                with Horizontal(classes="button_row"):
                    yield Button("🗑 Vider matches_todo", id="clear_queue", variant="warning")
                    yield Button("🗑 Vider matchs en cours (running)", id="clear_running", variant="warning")
                    yield Button("⛔ Annuler reprise d'un match", id="cancel_resume", variant="warning")
                    yield Button("devMode: ...", id="toggle_devmode", variant="default")
                    yield Button("📋 Copier matches_todo", id="copy_queue", variant="default")
                with TabbedContent(id="logs_tabs"):
                    for i, (_path, label) in enumerate(FIXED_LAUNCHERS):
                        with TabPane(label, id=f"logtab_{i}"):
                            with Horizontal(classes="script_row"):
                                yield Button("▶", id=f"logtoggle_{i}", classes="toggle_icon", variant="success")
                                yield Static(label, id=f"logstatus_{i}")
                                yield Button("📋", id=f"logcopy_{i}", classes="toggle_icon", variant="default")
                            # Les logs sont désormais affichés dans le terminal natif ouvert
                            # par ▶ (cf. start_launcher) -- on se contente ici de montrer la
                            # commande exacte lancée, pour pouvoir la relancer à la main.
                            yield Static("", id=f"logcmd_{i}", classes="log_cmd")
            with TabPane("Historique", id="tab_history"):
                yield DataTable(id="history_panel")
            with TabPane("Pertes", id="tab_losses"):
                yield DataTable(id="losses_panel")
            with TabPane("Mouvements", id="tab_mouvements"):
                yield DataTable(id="mouvements_panel")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#queue_panel", DataTable)
        table.add_columns("Match", "Ligue", "ScriptTypes", "Date/heure prévue")
        history_table = self.query_one("#history_panel", DataTable)
        history_table.add_columns("Match", "ScriptType", "Gain", "Terminé le")
        losses_table = self.query_one("#losses_panel", DataTable)
        losses_table.add_columns("ScriptType", "Perte", "Match")
        mouvements_table = self.query_one("#mouvements_panel", DataTable)
        mouvements_table.add_columns("Heure", "Emprunteur", "Match emprunteur", "Source", "Match source", "Perte avant", "Déduit", "Reste")
        self._match_tab_ids = set()
        self.set_interval(2.0, self.refresh_data)
        self.set_interval(3.0, self.refresh_fixed_log_headers)
        self.call_later(self.refresh_data)
        self.refresh_fixed_log_headers()
        self._refresh_log_commands()
        self._refresh_devmode_button()

    def _copy_text(self, text: str, export_name: str) -> None:
        """
        Copie `text` dans le presse-papier du terminal (OSC 52, cf. Textual
        App.copy_to_clipboard) -- ne fonctionne pas sur macOS Terminal.app
        (limite documentée de Textual), fonctionne sur la plupart des autres
        terminaux (iTerm2 avec l'option presse-papier activée, etc.). Écrit
        aussi systématiquement le texte dans DataFiles/exports/ comme filet de
        secours fiable quel que soit le terminal, demandé le 2026-10-17 car les
        tableaux (DataTable) n'implémentent pas la sélection de texte native de
        Textual (ALLOW_SELECT=False côté librairie).
        """
        self.copy_to_clipboard(text)
        try:
            export_dir = os.path.join(PROJECT_DIR, "DataFiles", "exports")
            os.makedirs(export_dir, exist_ok=True)
            path = os.path.join(export_dir, export_name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            self.notify(f"Copié (si le terminal le permet) + exporté vers {path}")
        except Exception as e:
            self.notify(f"Échec de l'export fichier : {e}", severity="error")

    def _refresh_devmode_button(self) -> None:
        try:
            button = self.query_one("#toggle_devmode", Button)
        except Exception:
            return
        on = get_dev_mode()
        button.label = f"devMode: {'ON' if on else 'OFF'}"
        button.variant = "warning" if on else "success"

    def refresh_fixed_log_headers(self) -> None:
        """Met à jour l'icône ▶/⏸ (verte/rouge) et le libellé au-dessus de chaque fenêtre de logs."""
        for i, (path, label) in enumerate(FIXED_LAUNCHERS):
            pid = launcher_pid(path)
            try:
                status = self.query_one(f"#logstatus_{i}", Static)
                button = self.query_one(f"#logtoggle_{i}", Button)
            except Exception:
                continue
            if pid:
                info = get_family_live_info(label) if label in FAMILY_SCRIPTTYPES else None
                if info:
                    gain_color = "green" if info["gain"] >= 0 else "red"
                    bet = info.get("last_bet")
                    bet_txt = (
                        f"mise {bet.get('montant')}€ @ {bet.get('cote')} ({bet.get('scriptType')})"
                        if bet else "aucune mise"
                    )
                    details = (
                        f" | match {info['matchname']} | set {info['set']} jeu {info['jeu']} "
                        f"({info['score']}) | perte en cours [yellow]{info['perte']:.2f}€[/yellow] | "
                        f"gain total [{gain_color}]{info['gain']:.2f}€[/{gain_color}] | {bet_txt}"
                    )
                elif label in FAMILY_SCRIPTTYPES:
                    details = " | en attente d'un match"
                else:
                    details = ""
                status.update(f"{label} — [b green]en cours[/b green] (pid {pid}){details}")
                button.label = "⏸"
                button.variant = "error"
            else:
                status.update(f"{label} — [dim]arrêté[/dim]")
                button.label = "▶"
                button.variant = "success"

    def _refresh_log_commands(self) -> None:
        """Affiche, sous chaque script, la commande exacte lancée par ▶ dans le terminal natif."""
        for i, (path, _label) in enumerate(FIXED_LAUNCHERS):
            try:
                static = self.query_one(f"#logcmd_{i}", Static)
            except Exception:
                continue
            static.update(build_launch_command(path))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "clear_queue":
            self.push_screen(
                ConfirmScreen(
                    "Vider entièrement la table matches_todo ?\n"
                    "Tous les matchs classés (non encore pariés) seront supprimés, en local "
                    "et sur la liste distante (ainsi que les matchs distants déjà passés)."
                ),
                self._on_clear_queue_confirmed,
            )
            return
        if button_id == "clear_running":
            self.push_screen(
                ConfirmScreen(
                    "Réinitialiser la table 'running' ?\n"
                    "À utiliser si un match reste marqué 'en cours' après un crash/kill "
                    "du bot alors qu'aucun match n'est réellement actif."
                ),
                self._on_clear_running_confirmed,
            )
            return
        if button_id == "cancel_resume":
            matchnames = get_running_matchnames()
            if not matchnames:
                self.notify("Aucun match 'en cours' à annuler.", severity="information")
            elif len(matchnames) == 1:
                self.push_screen(
                    ConfirmScreen(
                        f"Annuler la reprise de '{matchnames[0]}' ?\n"
                        "Le bot ne rouvrira plus ce match au prochain démarrage/cycle "
                        "de recherche ; il repartira sur une recherche normale."
                    ),
                    lambda confirmed: self._on_cancel_resume_confirmed(confirmed, matchnames[0]),
                )
            else:
                self.push_screen(SelectMatchScreen(matchnames), self._on_match_picked)
            return
        if button_id == "toggle_devmode":
            set_dev_mode(not get_dev_mode())
            self._refresh_devmode_button()
            return
        if button_id == "copy_queue":
            rows = get_matches_todo(limit=1_000_000)
            lines = ["Match\tLigue\tScriptTypes\tDate/heure prévue"]
            for match_id, players, league, script_types, match_date in rows:
                lines.append(f"{players or match_id}\t{league or ''}\t{script_types or '[]'}\t{match_date or '-'}")
            self._copy_text("\n".join(lines), "matches_todo.txt")
            return
        if button_id.startswith("logcopy_"):
            try:
                idx = int(button_id.split("_", 1)[1])
            except ValueError:
                return
            if idx < 0 or idx >= len(FIXED_LAUNCHERS):
                return
            path, label = FIXED_LAUNCHERS[idx]
            safe_label = re.sub(r"[^A-Za-z0-9_-]+", "_", label)
            self._copy_text(build_launch_command(path), f"launch_{safe_label}.txt")
            return
        if not button_id.startswith("logtoggle_"):
            return
        try:
            idx = int(button_id.split("_", 1)[1])
        except ValueError:
            return
        if idx < 0 or idx >= len(FIXED_LAUNCHERS):
            return
        path = FIXED_LAUNCHERS[idx][0]
        label = FIXED_LAUNCHERS[idx][1]
        if launcher_pid(path):
            self.push_screen(
                ConfirmScreen(
                    f"Arrêter le bot {label} ?\n"
                    "Le script en cours sera interrompu immédiatement (SIGTERM)."
                ),
                lambda confirmed: self._on_stop_confirmed(confirmed, path),
            )
        else:
            start_launcher(path)
            self.refresh_fixed_log_headers()

    def _on_stop_confirmed(self, confirmed: bool, path: str) -> None:
        if not confirmed:
            return
        stop_launcher(path)
        self.refresh_fixed_log_headers()

    def _on_clear_queue_confirmed(self, confirmed: bool) -> None:
        if not confirmed:
            return
        local_ids = clear_matches_todo()
        table = self.query_one("#queue_panel", DataTable)
        table.clear()
        if local_ids is None:
            self.notify("Échec du vidage local de matches_todo", severity="error")
            return

        def _purge():
            ok, ko = purge_remote_matches_todo(local_ids)
            msg = f"Liste distante : {ok} match(s) supprimé(s)" + (f", {ko} échec(s)" if ko else "")
            self.call_from_thread(self.notify, msg, severity="warning" if ko else "information")

        self.notify("Local vidé, purge de la liste distante en cours...")
        threading.Thread(target=_purge, daemon=True).start()

    def _on_clear_running_confirmed(self, confirmed: bool) -> None:
        if not confirmed:
            return
        clear_running_table()
        self.refresh_fixed_log_headers()

    def _on_match_picked(self, matchname) -> None:
        if not matchname:
            return
        self.push_screen(
            ConfirmScreen(
                f"Annuler la reprise de '{matchname}' ?\n"
                "Le bot ne rouvrira plus ce match au prochain démarrage/cycle de "
                "recherche ; il repartira sur une recherche normale."
            ),
            lambda confirmed: self._on_cancel_resume_confirmed(confirmed, matchname),
        )

    def _on_cancel_resume_confirmed(self, confirmed: bool, matchname: str) -> None:
        if not confirmed:
            return
        clear_running_match(matchname)
        self.refresh_fixed_log_headers()

    # ─── Raccourcis clavier ────────────────────────────────────────────────

    def action_goto_tab(self, tab_id: str) -> None:
        self.query_one(TabbedContent).active = tab_id

    async def action_manual_refresh(self) -> None:
        await self.refresh_data()
        self.refresh_fixed_log_headers()

    # ─── Rafraîchissement principal ───────────────────────────────────────

    async def refresh_data(self) -> None:
        balance, age = get_account_balance()
        balance_widget = self.query_one("#account_balance", Static)
        if balance is None:
            balance_widget.update("Solde : [dim]inconnu (en attente d'une page 1xBet)[/dim]")
        else:
            age_txt = f"il y a {int(age)}s" if age is not None and age < 120 else f"il y a {int(age // 60)}min" if age is not None else ""
            stale = age is not None and age > 300
            style = "dim" if stale else "bold green"
            balance_widget.update(f"Solde : [{style}]{balance:.2f}€[/{style}] [dim]({age_txt})[/dim]")

        running = get_running_matches()
        tabbed = self.query_one(TabbedContent)

        new_tab_ids = set()
        for matchname, scripttypes in running.items():
            tab_id = f"tab_match_{_sanitize_id(matchname)}"
            new_tab_ids.add(tab_id)
            content_id = f"content_{tab_id}"
            block = _render_match_block(matchname, scripttypes)
            if tab_id in self._match_tab_ids:
                try:
                    self.query_one(f"#{content_id}", Static).update(block)
                except Exception:
                    pass
            else:
                pane = TabPane(
                    matchname[:20],
                    Static(block, id=content_id, classes="match_content"),
                    id=tab_id,
                )
                await tabbed.add_pane(pane)
                self._match_tab_ids.add(tab_id)

        for tab_id in list(self._match_tab_ids - new_tab_ids):
            try:
                await tabbed.remove_pane(tab_id)
            except Exception:
                pass
            self._match_tab_ids.discard(tab_id)

        # table.clear() remet le scroll (haut ET gauche) à zéro -- on restaure les deux
        # juste après pour ne pas interrompre une lecture en cours (refresh_data tourne
        # toutes les 2s, cf. set_interval dans on_mount). Le scroll horizontal avait été
        # oublié initialement (seul scroll_y était restauré), d'où le défilement
        # horizontal qui revenait sans arrêt au début (rapporté le 2026-11-08).
        queue_count = get_matches_todo_count()
        self.query_one("#queue_count", Static).update(f"{queue_count} match(s) dans matches_todo")
        table = self.query_one("#queue_panel", DataTable)
        _queue_scroll_x, _queue_scroll_y = table.scroll_x, table.scroll_y
        table.clear()
        for match_id, players, league, script_types, match_date in get_matches_todo():
            table.add_row(players or match_id, league or "", script_types or "[]", match_date or "-")
        table.scroll_to(x=_queue_scroll_x, y=_queue_scroll_y, animate=False)

        history_table = self.query_one("#history_panel", DataTable)
        _history_scroll_x, _history_scroll_y = history_table.scroll_x, history_table.scroll_y
        history_table.clear()
        for match_id, script_type, gain, finished_at in get_match_history():
            gain_color = "green" if gain >= 0 else "red"
            history_table.add_row(
                match_id, script_type, Text(f"{gain:.2f}€", style=gain_color), finished_at
            )
        history_table.scroll_to(x=_history_scroll_x, y=_history_scroll_y, animate=False)
        history_table.scroll_to(y=_history_scroll_y, animate=False)

        losses_table = self.query_one("#losses_panel", DataTable)
        _losses_scroll_x, _losses_scroll_y = losses_table.scroll_x, losses_table.scroll_y
        losses_table.clear()
        for script_type, loss, matchname in get_current_losses():
            losses_table.add_row(script_type, Text(f"{loss:.2f}€", style="red"), matchname or "-")
        losses_table.scroll_to(x=_losses_scroll_x, y=_losses_scroll_y, animate=False)

        mouvements_table = self.query_one("#mouvements_panel", DataTable)
        _mvt_scroll_x, _mvt_scroll_y = mouvements_table.scroll_x, mouvements_table.scroll_y
        mouvements_table.clear()
        for ts, b_st, b_match, s_st, s_match, perte_avant, deduit, reste in get_perte_mouvements():
            heure = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else "-"
            mouvements_table.add_row(
                heure, b_st or "-", b_match or "-", s_st or "-", s_match or "-",
                f"{perte_avant:.2f}€" if perte_avant is not None else "-",
                Text(f"{deduit:.2f}€", style="yellow") if deduit is not None else "-",
                f"{reste:.2f}€" if reste is not None else "-",
            )
        mouvements_table.scroll_to(x=_mvt_scroll_x, y=_mvt_scroll_y, animate=False)


if __name__ == "__main__":
    Dashboard().run()
