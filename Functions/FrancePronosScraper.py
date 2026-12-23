# -*- coding: utf-8 -*-
"""
Scraper france-pronos.com via l'extension Chrome (session déjà connectée dans Chrome).
- Ouvre /pronostics dans un onglet dédié (port WS 10108, cf. WS_PORTS dans
  chrome_extension/service_worker.js) -- jamais l'onglet du placement de paris
- Lit les cartes div.app-prono-preview (action fp_get_cards de l'extension)
- Retourne une liste de dicts prêts pour run_francepronos_scrape (main-1.py)
"""
import datetime
import os
import re
import sys
import threading
from typing import Dict, List

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from Functions.Logs.Logger import log
from websocket_server import ExtensionBridge

PRONOS_URL = "https://www.france-pronos.com/pronostics"
TIPSTER_NAME = "FrancePronos"
FP_WS_PORT = 10108


class FrancePronosBridge(ExtensionBridge):
    def get_cards(self, max_wait_s: int = 60, stable_s: int = 6) -> Dict:
        resp = self._send_and_wait({
            'action': 'fp_get_cards',
            'maxWaitMs': max_wait_s * 1000,
            'stableMs': stable_s * 1000,
        }, timeout=max_wait_s + 20)
        return resp.get('result') or {'error': resp.get('error', 'no_result')}


_bridge = FrancePronosBridge(port=FP_WS_PORT)
_bridge_lock = threading.Lock()
_bridge_started = False


def _get_bridge() -> FrancePronosBridge:
    global _bridge_started
    with _bridge_lock:
        if not _bridge_started:
            _bridge.start()
            _bridge_started = True
    # L'extension retente ses ports déconnectés toutes les ~24s (alarme keepalive).
    _bridge.wait_connected(timeout=45)
    return _bridge


def _parse_odds(raw: str):
    m = re.search(r"\d+(?:[.,]\d+)?", raw or "")
    return float(m.group(0).replace(",", ".")) if m else None


def _split_teams(title: str):
    first_match = re.sub(r"\s*\([^)]*\)\s*$", "", (title or "").split(",")[0]).strip()
    parts = [p.strip() for p in first_match.split(" - ", 1)]
    return (parts[0], parts[1]) if len(parts) == 2 else (first_match, "")


def scrape_francepronos() -> List[Dict]:
    """Synchrone (appelé depuis le handler Telegram). Retourne les pronos du jour visibles."""
    try:
        bridge = _get_bridge()
        bridge.navigate(PRONOS_URL, force=True)
        data = bridge.get_cards()
    except Exception as e:
        log(f"[FrancePronos] ❌ Extension Chrome: {e}", "error", clear=False)
        return []

    if data.get("error"):
        log(f"[FrancePronos] ❌ Lecture page impossible: {data}", "error", clear=False)
        return []

    cards = data.get("cards") or []
    today = datetime.date.today().strftime("%d/%m/%Y")
    today_cards = [c for c in cards if not c.get("date") or c["date"] == today]
    locked = [c for c in today_cards if c.get("locked") or "premium" in (c.get("title") or "").lower()]
    log(f"[FrancePronos] {len(cards)} carte(s) sur la page, {len(today_cards)} du jour, {len(locked)} verrouillée(s)", "info", clear=False)
    if not cards and data.get("loggedOut"):
        log("[FrancePronos] ⚠️ Chrome n'est pas connecté à france-pronos.com", "warning", clear=False)
    if locked:
        log("[FrancePronos] ⚠️ Pronos réservés premium : abonnement du compte Chrome inactif ?", "warning", clear=False)

    results = []
    for c in today_cards:
        if c in locked:
            continue
        equipe_1, equipe_2 = _split_teams(c.get("title", ""))
        tipster_name = (c.get("tipster") or "").strip()
        results.append({
            "equipe_1": equipe_1,
            "equipe_2": equipe_2,
            "intitule": c.get("title", ""),
            "selection": c.get("selection", ""),
            "image": "",
            "odds": _parse_odds(c.get("odds", "")),
            "date": datetime.date.today().isoformat(),
            "sport": (c.get("sport") or "").capitalize(),
            "tipster": f"{TIPSTER_NAME} {tipster_name}" if tipster_name else TIPSTER_NAME,
        })
    return results
