"""
Claude via Claude Code en ligne de commande (abonnement) au lieu de l'API payante.

ClientClaudeCode expose la même interface que anthropic.Anthropic pour ce que le
projet utilise : client.messages.create(model, max_tokens, system, messages)
-> objet avec .content[0].text.

Réglages (.env) :
  USE_CLAUDE_CODE=1     active ce mode (prioritaire sur IA locale et API)
  CLAUDE_CODE_MODEL     modèle (défaut claude-sonnet-5-6 ; Haiku 4.5 inversait V1/V2 sur
                        un ticket de tennis réel, 4 lectures sur 5)
  CLAUDE_CODE_BIN       chemin de la commande (défaut ~/.local/bin/claude)

Prérequis, une seule fois par machine : claude auth login
"""
import json
import os
import subprocess
import tempfile
import threading
from types import SimpleNamespace

# Claude Code préfère une clé API à l'abonnement si elle est dans l'environnement
# (elle l'est : .env est chargé dans os.environ) -> on la retire pour cet appel.
_VARIABLES_EXCLUES = ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_API_KEY', 'CLAUDECODE')
_TIMEOUT_S = 120
_simultanes = threading.Semaphore(2)


def claude_code_actif() -> bool:
    return os.getenv('USE_CLAUDE_CODE', '0').lower() in ('1', 'true', 'yes')


def modele_claude_code() -> str:
    return os.getenv('CLAUDE_CODE_MODEL', 'claude-sonnet-5-6')


def _binaire() -> str:
    return os.path.expanduser(os.getenv('CLAUDE_CODE_BIN', '~/.local/bin/claude'))


class _Messages:
    def create(self, messages, max_tokens=None, system=None, model=None, **_ignore):
        if len(messages) != 1:
            raise ValueError("ClientClaudeCode : un seul message utilisateur attendu")
        contenu = messages[0]['content']
        if isinstance(contenu, str):
            contenu = [{'type': 'text', 'text': contenu}]
        entree = json.dumps({'type': 'user', 'message': {'role': 'user', 'content': contenu}})
        env = {k: v for k, v in os.environ.items() if k not in _VARIABLES_EXCLUES}
        env['MAX_THINKING_TOKENS'] = '0'  # comme l'appel API d'origine : lecture directe, plus rapide

        # Dossier vide + aucun outil : un ticket est du contenu externe, il ne doit
        # donner accès ni aux fichiers ni aux réglages du projet.
        with _simultanes, tempfile.TemporaryDirectory(prefix='claude_ticket_') as dossier:
            fichier_system = os.path.join(dossier, 'system.txt')
            with open(fichier_system, 'w', encoding='utf-8') as f:
                f.write(system or "Réponds exactement à la question posée, sans rien ajouter.")
            commande = [
                _binaire(), '-p', '--input-format', 'stream-json', '--output-format', 'stream-json',
                '--verbose', '--safe-mode', '--strict-mcp-config', '--no-session-persistence',
                '--tools', '', '--system-prompt-file', fichier_system,
                # `model` est ignoré : les scrapers passent un ancien Haiku codé en dur
                '--model', modele_claude_code(),
            ]
            r = subprocess.run(commande, input=entree + '\n', capture_output=True, text=True,
                               cwd=dossier, env=env, timeout=_TIMEOUT_S)

        resultat = None
        for ligne in r.stdout.splitlines():
            try:
                evt = json.loads(ligne)
            except ValueError:
                continue
            if evt.get('type') == 'result':
                resultat = evt
        if resultat is None or resultat.get('is_error') or not resultat.get('result'):
            detail = (resultat or {}).get('result') or r.stderr or r.stdout[-300:]
            raise RuntimeError(f"Claude Code (code {r.returncode}) : {str(detail)[:300]}")
        return SimpleNamespace(
            content=[SimpleNamespace(type='text', text=resultat['result'])],
            stop_reason=resultat.get('stop_reason'),
            usage=resultat.get('usage'),
        )


class ClientClaudeCode:
    def __init__(self):
        self.messages = _Messages()
