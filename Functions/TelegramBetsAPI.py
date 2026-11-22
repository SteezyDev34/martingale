"""
Module de gestion de l'API Telegram Bets.
Envoie et récupère les paris détectés via Telegram et GPT.
"""
import base64
import json
import os
from typing import Dict, List, Optional

import requests

import config

# Cache des expéditeurs ignorés (chargé à la demande)
_IGNORED_SENDERS = None


def load_ignored_senders() -> set:
    """
    Charge la liste des expéditeurs à ignorer depuis `conf/ignored_senders.txt`.
    Format attendu: une valeur par ligne, commentaires possibles avec '#'.
    Les usernames peuvent commencer par '@' ou non. Les chat IDs sont traités comme des chaînes.
    Retourne un set de chaînes en minuscules.
    """
    global _IGNORED_SENDERS
    if _IGNORED_SENDERS is not None:
        return _IGNORED_SENDERS

    ignored = set()
    try:
        base = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
        path = os.path.join(base, 'conf', 'ignored_senders.txt')
        if not os.path.exists(path):
            _IGNORED_SENDERS = ignored
            return ignored

        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                # Normaliser username: enlever @ et forcer minuscule
                normalized = line.lstrip('@').lower()
                ignored.add(normalized)
    except Exception as e:
        config.log(f"Erreur chargement ignored_senders: {e}", 'error')

    _IGNORED_SENDERS = ignored
    return ignored


def is_ignored_sender(sender_username: str = None, chat_id: Optional[int] = None) -> bool:
    """
    Vérifie si `sender_username` ou `chat_id` figure dans la liste d'ignore.
    Retourne True si l'expéditeur doit être ignoré.
    """
    ignored = load_ignored_senders()
    if sender_username:
        if sender_username.lstrip('@').lower() in ignored:
            return True
    if chat_id is not None:
        if str(chat_id) in ignored:
            return True
    return False


class TelegramBetsAPI:
    """
    Classe pour gérer l'API des paris Telegram.
    Permet d'envoyer, récupérer et gérer les paris extraits des messages Telegram.
    """

    def __init__(self):
        """Initialise l'instance de l'API avec l'URL de base."""
        self.base_url = f"{config.api_url}/telegram_bets"
        self.headers = {
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/122.0.0.0 Safari/537.36"
        }

    def send_bet_to_api(self, bet_data: Dict, message_original: str = None, sender_username: str = None) -> Optional[int]:
        """
        Envoie un pari extrait par GPT vers l'API.

        Args:
            bet_data (Dict): Données du pari extraites par GPT
            message_original (str, optional): Message Telegram original
            sender_username (str, optional): Username de l'expéditeur

        Returns:
            Optional[int]: ID du pari créé si l'envoi est réussi, None sinon -- le
                booléen de succès est donc `bet_id is not None` côté appelant. Retourne
                l'ID (plutôt qu'un simple bool comme avant le 2026-11-08) pour que
                l'image source puisse être archivée localement sous ce même ID (cf.
                SCRIPTS_WATCH/main-1.py, archive_ticket_image) -- l'API elle-même ne
                conserve jamais l'image (pas de colonne dédiée côté telegram_bets).
        """
        try:
            print(f"Envoi à l'API: {bet_data}")

            url = f"{self.base_url}/insert.php"

            response = requests.post(url, headers=self.headers, data=json.dumps(bet_data), timeout=10)

            if response.status_code == 200:
                try:
                    json_resp = response.json()
                    if json_resp.get('success'):
                        bet_id = json_resp.get('id')
                        config.log(f"Pari envoyé avec succès à l'API: ID {bet_id}", 'info', True)
                        return bet_id
                    else:
                        config.log(f"Erreur API: {json_resp.get('message')}", 'error', True)
                        return None
                except ValueError:
                    config.log("Réponse API invalide (pas de JSON)", 'warning', True)
                    return None
            else:
                config.log(f"Erreur HTTP lors de l'envoi du pari: {response.status_code} - {response.text}", 'error',
                           True)
                return None

        except Exception as e:
            config.log(f"Exception lors de l'envoi du pari à l'API: {str(e)}", 'error', True)
            return None

    def get_unprocessed_bets(self, limit: int = 50) -> List[Dict]:
        """
        Récupère les paris non traités depuis l'API.
        
        Args:
            limit (int): Nombre maximum de paris à récupérer
            
        Returns:
            List[Dict]: Liste des paris non traités
        """
        try:
            url = f"{self.base_url}/get.php"
            params = {
                "processed": "false",
                "limit": limit
            }

            response = requests.get(url, params=params, headers=self.headers, timeout=10)

            if response.status_code == 200:
                json_resp = response.json()
                if json_resp.get('success'):
                    return json_resp.get('data', [])
                else:
                    config.log(f"Erreur API lors de la récupération: {json_resp.get('message')}", 'error')
                    return []
            else:
                config.log(f"Erreur HTTP lors de la récupération: {response.status_code}", 'error')
                return []

        except Exception as e:
            config.log(f"Exception lors de la récupération des paris: {str(e)}", 'error')
            return []

    def get_bets_by_status(self, processed: int, limit: int = 30) -> List[Dict]:
        """
        Récupère les paris selon leur statut EXACT (0=non traité, 1=succès, 2=échec).
        Contrairement à get_unprocessed_bets() (toujours processed=0), permet aussi de
        lister les échecs (processed=2) -- utilisé par la commande Telegram /echecs
        pour la revue/relance manuelle (cf. SCRIPTS_WATCH/main-1.py).

        Args:
            processed (int): statut exact à filtrer (0, 1 ou 2)
            limit (int): nombre maximum de paris à récupérer

        Returns:
            List[Dict]: paris correspondants, triés par ID décroissant (le plus récent en premier)
        """
        try:
            url = f"{self.base_url}/get.php"
            params = {"processed": processed, "limit": limit}

            response = requests.get(url, params=params, headers=self.headers, timeout=10)

            if response.status_code == 200:
                json_resp = response.json()
                if json_resp.get('success'):
                    return json_resp.get('data', [])
                else:
                    config.log(f"Erreur API lors de la récupération (processed={processed}): {json_resp.get('message')}", 'error')
                    return []
            else:
                config.log(f"Erreur HTTP lors de la récupération (processed={processed}): {response.status_code}", 'error')
                return []

        except Exception as e:
            config.log(f"Exception lors de la récupération (processed={processed}): {str(e)}", 'error')
            return []

    def get_bet_by_id_direct(self, bet_id: int) -> Optional[Dict]:
        """
        Récupère UN SEUL pari par son ID via le filtre `id` de get.php (ajouté le
        2026-11-08). Remplace l'ancien get_bet_by_id() (module-level, plus bas) qui
        devait scanner jusqu'à 600 paris (2x get_bets_by_status(limit_each=300)) pour
        n'en garder qu'un seul -- latence perceptible signalée par l'utilisateur entre
        le clic sur "🔄 Relancer" et l'affichage de l'aperçu.
        """
        try:
            url = f"{self.base_url}/get.php"
            params = {"id": bet_id}
            response = requests.get(url, params=params, headers=self.headers, timeout=10)

            if response.status_code == 200:
                json_resp = response.json()
                if json_resp.get('success'):
                    data = json_resp.get('data', [])
                    return data[0] if data else None
                else:
                    config.log(f"Erreur API lors de la récupération du pari {bet_id}: {json_resp.get('message')}", 'error')
                    return None
            else:
                config.log(f"Erreur HTTP lors de la récupération du pari {bet_id}: {response.status_code}", 'error')
                return None

        except Exception as e:
            config.log(f"Exception lors de la récupération du pari {bet_id}: {str(e)}", 'error')
            return None

    def mark_bet_as_processed(self, bet_id: int, processed: int = 1,
                               error: str = None, bookmaker: str = None, candidates: list = None) -> bool:
        """
        Marque un pari comme traité dans l'API.

        Args:
            bet_id (int): ID du pari à marquer comme traité
            processed (int): Statut à définir (1=succès, 2=échec, 0=remise en file)
            error, bookmaker, candidates (optionnels) : raison de l'échec, exposée
                via l'API (colonnes error/bookmaker/candidates, ajoutées le
                2026-10-18) pour que le skill de revue des paris en erreur puisse
                lire ça depuis N'IMPORTE QUELLE machine -- Logs/bet_traces/ est
                local à celle qui a exécuté le placement, pas consultable à
                distance.

        Returns:
            bool: True si la mise à jour est réussie, False sinon
        """
        try:
            url = f"{self.base_url}/update.php"
            data = {
                "id": bet_id,
                "processed": processed
            }
            if error is not None:
                data["error"] = error
            if bookmaker is not None:
                data["bookmaker"] = bookmaker
            if candidates:
                data["candidates"] = candidates

            response = requests.post(url, headers=self.headers, data=json.dumps(data), timeout=10)

            if response.status_code == 200:
                json_resp = response.json()
                if json_resp.get('success'):
                    config.log(f"Pari {bet_id} marqué comme traité", 'info')
                    return True
                else:
                    config.log(f"Erreur lors du marquage du pari {bet_id}: {json_resp.get('message')}", 'error')
                    return False
            else:
                config.log(f"Erreur HTTP lors du marquage: {response.status_code}", 'error')
                return False

        except Exception as e:
            config.log(f"Exception lors du marquage du pari {bet_id}: {str(e)}", 'error')
            return False

    def delete_bet(self, bet_id: int) -> bool:
        """
        Supprime définitivement un pari via DELETE /telegram_bets/delete.php (endpoint
        déjà existant côté API, jusqu'ici inutilisé par ce bot) -- pour le bouton
        "🗑 Supprimer" de /echecs (cf. SCRIPTS_WATCH/main-1.py), qui vise les paris dont
        le match est déjà passé et qu'aucun placement/retraitement ne peut plus
        concerner, contrairement à "❌ Annuler" qui laisse le pari en l'état.

        Returns:
            bool: True si la suppression est réussie, False sinon
        """
        try:
            url = f"{self.base_url}/delete.php"
            response = requests.delete(url, headers=self.headers, data=json.dumps({"id": bet_id}), timeout=10)

            if response.status_code == 200:
                json_resp = response.json()
                if json_resp.get('success'):
                    config.log(f"Pari {bet_id} supprimé", 'info')
                    return True
                else:
                    config.log(f"Erreur lors de la suppression du pari {bet_id}: {json_resp.get('message')}", 'error')
                    return False
            else:
                # Idempotent : "Pari non trouvé" (delete.php renvoie 400 si déjà
                # supprimé) compte comme un succès, pas un échec -- l'état final visé
                # (le pari n'existe plus) est déjà atteint. Sans ça, un double-clic ou
                # une redélivrance du callback_query Telegram (constaté le 2026-11-08 :
                # 2 requêtes de suppression à 2s d'écart pour le même pari) affichait à
                # tort "❌ Échec" après une suppression qui avait pourtant réussi.
                try:
                    message = response.json().get('message', '') or ''
                except Exception:
                    message = ''
                if 'non trouvé' in message.lower():
                    config.log(f"Pari {bet_id} déjà supprimé (requête redondante, traité comme succès)", 'info')
                    return True
                config.log(f"Erreur HTTP lors de la suppression: {response.status_code}", 'error')
                return False

        except Exception as e:
            config.log(f"Exception lors de la suppression du pari {bet_id}: {str(e)}", 'error')
            return False

    def get_bets_by_tipster(self, tipster: str, processed: Optional[bool] = None, limit: int = 50) -> List[Dict]:
        """
        Récupère les paris d'un tipster spécifique.
        
        Args:
            tipster (str): Nom du tipster
            processed (bool, optional): Filtrer par statut traité/non traité
            limit (int): Nombre maximum de paris à récupérer
            
        Returns:
            List[Dict]: Liste des paris du tipster
        """
        try:
            url = f"{self.base_url}/get.php"
            params = {
                "tipster": tipster,
                "limit": limit
            }

            if processed is not None:
                params["processed"] = "true" if processed else "false"

            response = requests.get(url, params=params, headers=self.headers, timeout=10)

            if response.status_code == 200:
                json_resp = response.json()
                if json_resp.get('success'):
                    return json_resp.get('data', [])
                else:
                    config.log(f"Erreur API: {json_resp.get('message')}", 'error')
                    return []
            else:
                config.log(f"Erreur HTTP: {response.status_code}", 'error')
                return []

        except Exception as e:
            config.log(f"Exception lors de la récupération pour {tipster}: {str(e)}", 'error')
            return []


# Instance globale de l'API
telegram_bets_api = TelegramBetsAPI()


def get_pending_and_failed_bets(limit_each: int = 20) -> List[Dict]:
    """
    Paris non traités (0) + en échec (2), fusionnés et triés par ID décroissant --
    pour la commande Telegram /echecs (revue/relance manuelle, cf. main-1.py).
    Exclut volontairement les paris réussis (1).
    """
    pending = telegram_bets_api.get_bets_by_status(0, limit_each)
    failed = telegram_bets_api.get_bets_by_status(2, limit_each)
    combined = pending + failed
    combined.sort(key=lambda b: int(b.get('id') or 0), reverse=True)
    return combined


def get_bet_by_id(bet_id: int) -> Optional[Dict]:
    """
    Cherche un pari précis par son ID, parmi les non traités/en échec uniquement --
    utilise le filtre `id` de get.php (ajouté le 2026-11-08) pour une recherche
    directe en base, au lieu de scanner jusqu'à 600 paris (2x limit_each=300) pour
    n'en garder qu'un seul -- latence perceptible entre le clic sur "🔄 Relancer" et
    l'affichage de l'aperçu, signalée par l'utilisateur. On reste volontairement dans
    le même périmètre que /echecs (processed 0 ou 2 uniquement, pas de paris déjà
    réussis) en filtrant le statut après coup.
    """
    bet = telegram_bets_api.get_bet_by_id_direct(bet_id)
    if bet and int(bet.get('processed') if bet.get('processed') is not None else -1) in (0, 2):
        return bet
    return None


def send_bet_data_to_api(bet_data: Dict, message_original: str = None, sender_username: str = None, image_path: str = None) -> bool:
    """
    Fonction utilitaire pour envoyer des données de pari à l'API.

    Args:
        bet_data (Dict): Données du pari extraites par GPT
        message_original (str, optional): Message Telegram original
        sender_username (str, optional): Username de l'expéditeur
        image_path (str, optional): Chemin vers l'image source — encodée en base64 et ajoutée sous la clé 'image_base64'

    Returns:
        bool: True si l'envoi est réussi, False sinon
    """
    if image_path:
        try:
            with open(image_path, 'rb') as f:
                bet_data['image_base64'] = base64.b64encode(f.read()).decode('utf-8')
        except Exception as e:
            config.log(f"Impossible d'encoder l'image en base64 ({image_path}): {e}", 'warning')
    return telegram_bets_api.send_bet_to_api(bet_data, message_original, sender_username)


def _auxotracker_headers() -> Dict:
    token = getattr(config, 'AUXOBOT_TOKEN', None)
    return {
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json',
    }


def send_bet_to_auxotracker(bet_dict: Dict) -> Optional[int]:
    """
    Envoie un pari à POST /api/auxobot/bets sur AuxoTracker.
    Retourne l'ID du pari créé, ou None en cas d'erreur.
    """
    try:
        base = getattr(config, 'AUXOTRACK_API_URL', 'https://api.auxotracker.fr')
        url = f"{base}/api/auxobot/bets"
        response = requests.post(url, headers=_auxotracker_headers(), json=bet_dict, timeout=15, verify=False)
        if response.ok:
            data = response.json()
            bet_id = data.get('data', {}).get('id') if isinstance(data.get('data'), dict) else data.get('id')
            config.log(f"Pari envoyé AuxoTracker ID={bet_id}", 'info', False)
            return bet_id
        else:
            config.log(f"Erreur AuxoTracker POST: {response.status_code} {response.text[:200]}", 'warning', False)
            return None
    except Exception as e:
        config.log(f"Exception send_bet_to_auxotracker: {e}", 'warning', False)
        return None


def update_bet_result_auxotracker(bet_id: int, result: str) -> bool:
    """
    Met à jour le résultat d'un pari via PATCH /api/auxobot/bets/{id}.
    result doit être 'win' ou 'lost'.
    """
    try:
        base = getattr(config, 'AUXOTRACK_API_URL', 'https://api.auxotracker.fr')
        url = f"{base}/api/auxobot/bets/{bet_id}"
        response = requests.patch(url, headers=_auxotracker_headers(), json={'result': result}, timeout=15, verify=False)
        if response.ok:
            config.log(f"Résultat AuxoTracker mis à jour: ID={bet_id} result={result}", 'info', False)
            return True
        else:
            config.log(f"Erreur AuxoTracker PATCH: {response.status_code} {response.text[:200]}", 'warning', False)
            return False
    except Exception as e:
        config.log(f"Exception update_bet_result_auxotracker: {e}", 'warning', False)
        return False


_RESULT_QUEUE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'api_result_queue.json')


def _load_result_queue() -> list:
    try:
        with open(_RESULT_QUEUE_PATH, 'r') as f:
            return json.load(f)
    except Exception:
        return []


def _save_result_queue(queue: list) -> None:
    try:
        with open(_RESULT_QUEUE_PATH, 'w') as f:
            json.dump(queue, f)
    except Exception:
        pass


def queue_bet_result(api_bet_id: int, result: str) -> None:
    """Ajoute un résultat en attente dans la queue persistante (JSON + mémoire)."""
    entry = {'id': api_bet_id, 'result': result}
    if not hasattr(config, '_api_result_queue'):
        config._api_result_queue = _load_result_queue()
    if not any(e['id'] == api_bet_id for e in config._api_result_queue):
        config._api_result_queue.append(entry)
        _save_result_queue(config._api_result_queue)


def flush_api_result_queue() -> None:
    """
    Envoie en batch tous les résultats en attente (queue JSON persistante).
    Appelé en fin de match — 0 latence pendant la boucle critique.
    """
    if not hasattr(config, '_api_result_queue'):
        config._api_result_queue = _load_result_queue()
    queue = config._api_result_queue
    if not queue:
        return
    sent_ids = []
    for entry in queue:
        try:
            if update_bet_result_auxotracker(entry['id'], entry['result']):
                sent_ids.append(entry['id'])
        except Exception:
            pass
    config._api_result_queue = [e for e in queue if e['id'] not in sent_ids]
    _save_result_queue(config._api_result_queue)


def get_unprocessed_telegram_bets(limit: int = 50) -> List[Dict]:
    """
    Fonction utilitaire pour récupérer les paris non traités.
    
    Args:
        limit (int): Nombre maximum de paris à récupérer
        
    Returns:
        List[Dict]: Liste des paris non traités
    """
    return telegram_bets_api.get_unprocessed_bets(limit)


def mark_telegram_bet_processed(bet_id: int) -> bool:
    """
    Fonction utilitaire pour marquer un pari comme traité.
    
    Args:
        bet_id (int): ID du pari à marquer comme traité
        
    Returns:
        bool: True si la mise à jour est réussie, False sinon
    """
    return telegram_bets_api.mark_bet_as_processed(bet_id)
