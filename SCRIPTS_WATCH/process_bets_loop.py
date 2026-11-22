"""
Boucle autonome de placement des paris Telegram en file d'attente — remplace les
appels manuels/répétés au skill Claude Code "/loop". Pur Python, aucun coût LLM :
appelle process_api_bets() en continu, avec une pause entre chaque passage.
"""
import sys
import os
import time

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from Functions.ProcessTelegramBets import process_api_bets
from Functions.Logs.Logger import log

POLL_INTERVAL = 30  # secondes entre deux passages de la file d'attente
HEARTBEAT_EVERY = 10  # passages silencieux avant un message "toujours en vie"


def _log_code_freshness():
    """
    Log l'heure de dernière modification des fichiers-clés du pipeline de
    placement au démarrage -- ajouté le 2026-11-10 après avoir découvert qu'un
    process_bets_loop.py tournait depuis 17h27 la veille sans jamais recharger
    une dizaine de correctifs appliqués entre-temps (timeout navigate, garde
    mise négative, retry transitoire, etc.) : un process Python ne relit jamais
    le code sur disque une fois démarré, donc toute édition de fichier après le
    lancement reste invisible jusqu'au prochain redémarrage. Ce log permet de
    repérer ce décalage d'un coup d'œil (comparer l'heure de démarrage, déjà
    loggée, aux mtimes ci-dessous) plutôt que de le découvrir après des heures
    de débogage sur un process obsolète.
    """
    try:
        import datetime
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        files = [
            "Functions/ProcessTelegramBets.py",
            "Functions/Bookmakers/StakeScraper.py",
            "Functions/Bookmakers/StakeBridge.py",
            "Functions/Bookmakers/router.py",
            "websocket_server.py",
        ]
        lines = []
        for rel in files:
            path = os.path.join(base, rel)
            if os.path.exists(path):
                mtime = datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S")
                lines.append(f"{rel}={mtime}")
        log("🕐 Dernière modif des fichiers-clés: " + " | ".join(lines), "info")
    except Exception as e:
        log(f"⚠️ _log_code_freshness échoué: {e}", "warning")


def main():
    log("🔁 Boucle de placement des paris démarrée", "info")
    _log_code_freshness()
    silent_cycles = 0
    while True:
        try:
            processed = process_api_bets(limit=10)
            if processed:
                log(f"✅ {processed} pari(s) traité(s) ce passage", "info")
                silent_cycles = 0
            else:
                # process_api_bets() ne log rien si la file est vide -- sans ce
                # heartbeat, la boucle semble "bloquée" pendant les silences
                # (observé le 2026-10-16 : confusion de l'utilisateur en lancant
                # process_bets_loop.py avec aucun pari en attente).
                silent_cycles += 1
                if silent_cycles >= HEARTBEAT_EVERY:
                    log(f"😴 Toujours en vie, aucun pari en attente depuis {silent_cycles * POLL_INTERVAL}s", "info")
                    silent_cycles = 0
        except Exception as e:
            log(f"⚠️ Erreur pendant process_api_bets: {e}", "error")
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
