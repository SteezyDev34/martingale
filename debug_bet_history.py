"""
Script de debug UNIQUEMENT lecture : se connecte à l'extension Chrome sur le
port dédié à 4P6P-1 (9004, libre car le process est arrêté) et lit le texte
visible de la page -- pour inspecter l'onglet "historique de paris" déjà
ouvert (process arrêté depuis ~19h24 le 2026-11-06, balance en baisse
constatée par l'utilisateur, demande d'inspection de tous les paris placés
après 17h tous scriptTypes confondus).

Pré-requis :
1. L'onglet Chrome doit déjà être ouvert sur la page historique de paris
   1xBet (celle visible dans la capture d'écran de l'utilisateur).
2. Avoir rechargé l'extension dans chrome://extensions si elle a été
   modifiée récemment (nouvelle action debug_get_text ajoutée le 2026-11-06
   dans chrome_extension/service_worker.js).
3. Port 9004 doit être libre : vérifié via `lsof -nP -iTCP:9004 -sTCP:LISTEN`
   avant de lancer (4P6P-1.py n'est plus dans `ps`).

Usage :
    venv/bin/python3 debug_bet_history.py
"""
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import config
from websocket_server import start_bridge, bridge

print("Démarrage du bridge sur le port 9004 (attente de connexion de l'extension Chrome)...")
start_bridge(wait_timeout=30, port=9004)
print("Bridge connecté.")

url = input("Colle l'URL complète de l'onglet déjà ouvert sur l'historique de paris : ").strip()
nav = bridge.navigate(url)
print("navigate ack:", nav)

print("Lecture du HTML brut de la page (document.body)...")
result = bridge.debug_get_text(max_len=20000, html=True)
print()
print("=" * 70)
if result.get('error'):
    print("Erreur:", result.get('error'))
else:
    text = result.get('text', '')
    print(text)
    if result.get('truncated'):
        print("\n[... texte tronqué à 20000 caractères ...]")
print("=" * 70)
