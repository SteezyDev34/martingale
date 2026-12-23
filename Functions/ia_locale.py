"""
IA locale (Ollama) utilisable à la place du client Anthropic.

ClientIALocale expose la même interface que anthropic.Anthropic pour ce que le
projet utilise : client.messages.create(model, max_tokens, system, messages)
-> objet avec .content[0].text. Les appels existants n'ont donc pas à changer.

Réglages (.env) :
  USE_IA_LOCALE=1            active l'IA locale (prioritaire sur Claude/Perplexity/OpenAI)
  IA_LOCALE_MODEL            modèle Ollama
  IA_LOCALE_URL              adresse du serveur Ollama
  IA_LOCALE_DIR              dossier contenant ollama/ et modeles/ (démarrage auto)
  IA_LOCALE_NUM_CTX          taille de contexte (les prompts d'extraction sont longs)
"""
import json
import os
import re
import subprocess
import threading
import time
from types import SimpleNamespace

import requests

_start_lock = threading.Lock()


def ia_locale_active() -> bool:
    return os.getenv('USE_IA_LOCALE', '0').lower() in ('1', 'true', 'yes')


def _url() -> str:
    return os.getenv('IA_LOCALE_URL', 'http://127.0.0.1:11434').rstrip('/')


def modele_local() -> str:
    return os.getenv('IA_LOCALE_MODEL', 'qwen3.5:4b')


def _serveur_repond() -> bool:
    try:
        return requests.get(f"{_url()}/api/version", timeout=2).ok
    except requests.RequestException:
        return False


def demarrer_serveur(attente_s: int = 30) -> None:
    """Démarre Ollama depuis IA_LOCALE_DIR s'il ne répond pas déjà."""
    with _start_lock:
        if _serveur_repond():
            return
        base = os.getenv('IA_LOCALE_DIR', '/Volumes/SSD BLACK/IA-LOCALE')
        binaire = os.path.join(base, 'ollama', 'ollama')
        if not os.path.exists(binaire):
            raise RuntimeError(f"IA locale injoignable et {binaire} introuvable (SSD débranché ?)")
        env = dict(os.environ, OLLAMA_MODELS=os.path.join(base, 'modeles'),
                   OLLAMA_HOST=_url().split('://', 1)[-1])
        subprocess.Popen([binaire, 'serve'], cwd=os.path.dirname(binaire), env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        fin = time.time() + attente_s
        while time.time() < fin:
            if _serveur_repond():
                return
            time.sleep(0.5)
        raise RuntimeError(f"Ollama n'a pas démarré en {attente_s}s")


def _convertir(message: dict) -> dict:
    """Message au format Anthropic -> format Ollama."""
    contenu = message['content']
    if isinstance(contenu, str):
        return {'role': message['role'], 'content': contenu}
    sortie = {'role': message['role'],
              'content': "\n".join(b['text'] for b in contenu if b['type'] == 'text')}
    images = [b['source']['data'] for b in contenu if b['type'] == 'image']
    if images:
        sortie['images'] = images
    return sortie


# Un petit modèle perd les règles noyées dans le long prompt : on répète à la
# fin celles dont l'oubli change le pari. (Un schéma JSON imposé via `format` a
# été essayé : la génération boucle sans fin sur certains tickets.)
def rappel_extraction(date_defaut: str) -> str:
    return (
        "\n\nRAPPEL AVANT DE RÉPONDRE :\n"
        "- Chaque élément de matches contient TOUS ces champs : date, equipe_1, equipe_2, "
        "categorie, type_de_pari, selection, odds, sport, intitule.\n"
        "- odds = la cote affichée sur le ticket, en nombre ('1,56' -> 1.56), null si absente.\n"
        f"- date au format JJ/MM/AAAA. Si le ticket n'affiche pas de date : {date_defaut}.\n"
        "- Si un NOM DE JOUEUR accompagne une statistique (points, rebonds, passes, tirs...), "
        "c'est un pari sur ce joueur : selection = '{Joueur} - Plus de X' ou '{Joueur} - Moins de X', "
        "sans le nom de la statistique (elle va dans intitule), jamais 'Total Individuel'.\n"
        "- Un élément de matches par ligne de pari du ticket, ni plus ni moins.\n"
        "- Uniquement le JSON."
    )


class _Messages:
    def create(self, messages, max_tokens=1024, system=None, model=None,
               rappel=''):
        # `model` est ignoré : les appelants passent un nom de modèle Claude.
        demarrer_serveur()
        corps = {
            'model': modele_local(),
            'messages': ([{'role': 'system', 'content': system}] if system else [])
                        + [_convertir(m) for m in messages],
            'stream': False,
            'think': False,
            'keep_alive': '30m',
            'options': {'temperature': 0, 'num_predict': max_tokens,
                        'num_ctx': int(os.getenv('IA_LOCALE_NUM_CTX', '32768'))},
        }
        if rappel:
            corps['messages'][-1]['content'] += rappel
        r = requests.post(f"{_url()}/api/chat", json=corps, timeout=300)
        if not r.ok:
            raise RuntimeError(f"IA locale HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        if rappel and data.get('done_reason') == 'length':
            raise RuntimeError("IA locale : réponse tronquée")
        return SimpleNamespace(
            content=[SimpleNamespace(type='text', text=data['message']['content'])],
            stop_reason=data.get('done_reason'),
            usage=SimpleNamespace(input_tokens=data.get('prompt_eval_count'),
                                  output_tokens=data.get('eval_count')),
        )


class ClientIALocale:
    def __init__(self):
        self.messages = _Messages()


def _nombre(v):
    try:
        return float(str(v).replace(',', '.'))
    except ValueError:
        return None


def _relire_cotes(image_b64: str, system: str = None) -> list:
    """Question dédiée : le petit modèle oublie souvent la cote dans l'extraction complète.
    `system` doit être celui de l'extraction : même préfixe = cache Ollama conservé
    (sinon les ~10 000 tokens de règles sont relus au ticket suivant)."""
    r = _Messages().create(max_tokens=200, system=system, messages=[{'role': 'user', 'content': [
        {'type': 'image', 'source': {'data': image_b64}},
        {'type': 'text', 'text': (
            "Autre question sur ce ticket, sans refaire l'extraction : donne la cote de chaque ligne de pari, de haut en bas "
            "(nombre décimal à côté du pari, ex: 1,56), sans la cote totale ni le seuil du pari "
            "(le nombre après 'Plus de' / 'Moins de'). "
            "Réponds uniquement par une liste JSON de nombres, ex: [1.56]")}]}])
    m = re.search(r'\[[^\]]*\]', r.content[0].text)
    return json.loads(m.group(0)) if m else []


def finaliser_extraction(texte_json: str, image_b64: str = None, system: str = None) -> str:
    """Normalise et contrôle une extraction (IA locale ou Claude Code). Lève ValueError plutôt que de
    laisser partir un pari sans cote : la mise est calculée à partir d'elle."""
    data = json.loads(texte_json)
    matches = data.get('matches', [])
    for m in matches:
        m['odds'] = _nombre(m.get('odds'))
        # 'Joueur - Plus de 1.5 tirs réussis' -> 'Joueur - Plus de 1.5' (la stat reste dans intitule)
        m['selection'] = re.sub(r'^(.+ - (?:Plus|Moins) de \d+(?:[.,]\d+)?)\s.*$', r'\1',
                                str(m.get('selection', '')))
    for m in matches:
        e1, e2 = (str(m.get(k) or '').strip().lower() for k in ('equipe_1', 'equipe_2'))
        if not e1 or not e2 or e1 == e2:
            raise ValueError(f"Équipes incomplètes, pari refusé ({texte_json[:200]})")
    if image_b64 and any(m['odds'] is None for m in matches):
        cotes = [_nombre(c.get('odds') if isinstance(c, dict) else c) for c in _relire_cotes(image_b64, system)]
        if len(cotes) == len(matches):
            for m, c in zip(matches, cotes):
                m['odds'] = m['odds'] or c
    if any(not m['odds'] or m['odds'] <= 1 for m in matches):
        raise ValueError(f"Cote illisible, pari refusé ({texte_json[:200]})")
    return json.dumps(data, ensure_ascii=False)
