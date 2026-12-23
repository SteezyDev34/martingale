import json
import os
import ssl

import urllib3

# Configuration SSL pour éviter les erreurs de certificat
os.environ['PYTHONHTTPSVERIFY'] = '0'
os.environ['CURL_CA_BUNDLE'] = ''
os.environ['REQUESTS_CA_BUNDLE'] = ''
os.environ['SSL_VERIFY'] = 'False'

# Désactiver la vérification SSL par défaut
ssl._create_default_https_context = ssl._create_unverified_context

# Désactiver les avertissements SSL
try:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except:
    pass

import telepot
import config

# Configuration SSL pour requests
import requests.adapters

# Configuration de session avec SSL désactivé
session = requests.Session()
session.verify = False

api_id = '5493357'
api_hash = 'd4b28d840d67f37e8f98df2c9778bb74'
CHANNEL = "Test channel code"
TEL = "+33626996498"

auxo_bot_id = "820171667"
channel_com2_bot = '-1001699523977'
group_AuxoAnalytix = '-1001672474839'
groupID = "-540044043"
alertGroup = "-1001848207367"
freeGroup = "-1001315247334"
"""auxoInvestGroup = "-540044043"""
auxoInvestGroup = "-1001441208953"

cmd = [
    {
        "command": "echecs",
        "description": "Voir les paris en erreur / non traités"
    },
    {
        "command": "relance_scraping",
        "description": "Relancer AdrBetting VIP, France Pronos et Tempête"
    },
    {
        "command": "relance_canaux",
        "description": "Vérifier les derniers messages des canaux AdrBetting/Tennistiqueur/Tempête"
    },
    {
        "command": "perte_globale",
        "description": "Voir la perte globale actuelle"
    }]


# Token du bot
BOT_TOKEN = os.environ['TELEGRAM_BOT_TOKEN']  # défini dans .env (chargé par config)


def set_commands(cmd):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/setMyCommands?commands="
    cmd = json.dumps(cmd)
    url = url + str(cmd)
    response = session.get(url, verify=False)
    if str(response) == "<Response [200]>":
        print('Commands set!')
    else:
        print('Une erreur s\'est produite : ' + str(response))


global bot
try:
    set_commands(cmd)
except Exception as _e:
    print(f'set_commands ignoré (réseau): {_e}')

# Initialiser telepot avec gestion d'erreur
try:
    bot = telepot.Bot(BOT_TOKEN)
except Exception as e:
    print(f"Erreur lors de l'initialisation de telepot : {e}")
    bot = None


def send_telegram(groupid, message):
    try:
        # Utiliser requests directement avec notre session SSL configurée
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        data = {
            'chat_id': groupid,
            'text': message
        }
        response = session.post(url, data=data, verify=False)
        if response.status_code != 200:
            print(f"Erreur HTTP {response.status_code}: {response.text}")
    except Exception as e:
        print(f"Une erreur est survenue : {e}")


def send_chat_action(groupid, action="typing"):
    """
    Indicateur natif Telegram ("⌨️ en train d'écrire...") -- repli le plus proche d'un
    "toast" pour une COMMANDE tapée (pas un clic de bouton, le seul cas où Telegram a un
    vrai toast via answerCallbackQuery). Disparaît tout seul après ~5s et ne laisse
    aucun message dans l'historique, contrairement à un message texte "⏳ ...". Demande
    utilisateur du 2026-11-08 : utilisé pour /echecs et /perte_globale (réponse quasi
    immédiate, la fenêtre de 5s suffit) -- PAS pour /relance_scraping, dont le
    traitement peut dépasser 5s (le message "⏳ Relance du scraping..." existant reste
    plus adapté là, un indicateur qui disparaît pendant l'attente serait trompeur).
    """
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendChatAction"
        data = {'chat_id': groupid, 'action': action}
        response = session.post(url, data=data, verify=False)
        if response.status_code != 200:
            print(f"Erreur HTTP {response.status_code}: {response.text}")
    except Exception as e:
        print(f"Une erreur est survenue : {e}")


def send_telegram_photo(groupid, photo, caption=""):
    """
    Envoie une photo avec légende. `photo` peut être une URL publique (Telegram
    la télécharge lui-même, ex: image de ticket FrancePronos) ou un chemin de
    fichier local (uploadé en multipart). En cas d'échec (URL invalide, image
    trop lourde, etc.), retombe automatiquement sur un message texte simple
    avec `caption` pour ne jamais perdre la notification.
    """
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        if photo.startswith("http://") or photo.startswith("https://"):
            data = {'chat_id': groupid, 'caption': caption, 'photo': photo}
            response = session.post(url, data=data, verify=False)
        else:
            with open(photo, 'rb') as f:
                response = session.post(
                    url, data={'chat_id': groupid, 'caption': caption}, files={'photo': f}, verify=False
                )
        if response.status_code != 200:
            print(f"Erreur HTTP {response.status_code}: {response.text}")
            send_telegram(groupid, caption)
            return False
        return True
    except Exception as e:
        print(f"Une erreur est survenue (send_telegram_photo) : {e}")
        send_telegram(groupid, caption)
        return False


def _build_inline_keyboard(buttons):
    """`buttons`: liste de lignes, chaque ligne une liste de tuples (label, callback_data)."""
    return {"inline_keyboard": [[{"text": label, "callback_data": cb} for label, cb in row] for row in buttons]}


def send_telegram_buttons(groupid, message, buttons):
    """
    Envoie un message avec un clavier inline (boutons cliquables) -- utilisé par la
    commande /echecs (cf. SCRIPTS_WATCH/main-1.py) pour relancer un pari en un clic au
    lieu de répondre avec son ID en texte. `buttons`: liste de lignes, chaque ligne une
    liste de tuples (label, callback_data) -- callback_data limité à 64 octets par
    Telegram, garder les valeurs courtes (ex: 'preview:901').
    Retourne le message_id envoyé (pour pouvoir l'éditer ensuite via
    edit_telegram_message), ou None en cas d'échec.
    """
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        data = {
            'chat_id': groupid,
            'text': message,
            'reply_markup': json.dumps(_build_inline_keyboard(buttons)),
        }
        response = session.post(url, data=data, verify=False)
        if response.status_code != 200:
            print(f"Erreur HTTP {response.status_code}: {response.text}")
            return None
        return response.json().get('result', {}).get('message_id')
    except Exception as e:
        print(f"Une erreur est survenue (send_telegram_buttons) : {e}")
        return None


def send_telegram_photo_bytes(groupid, photo_bytes: bytes, caption="", buttons=None):
    """
    Envoie une photo à partir de bytes bruts (pas un chemin de fichier ni une URL) --
    utilisé pour l'image source d'un ticket, décodée depuis bet_data['image_base64']
    (l'API la stocke nichée dans la colonne `selection`, cf.
    Functions.ProcessTelegramBets.preview_bet). `buttons` au même format que
    send_telegram_buttons. Retourne le message_id envoyé, ou None en cas d'échec
    (l'appelant doit alors retomber sur send_telegram_buttons en texte seul).
    """
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        data = {'chat_id': groupid, 'caption': caption}
        if buttons:
            data['reply_markup'] = json.dumps(_build_inline_keyboard(buttons))
        files = {'photo': ('ticket.jpg', photo_bytes)}
        response = session.post(url, data=data, files=files, verify=False)
        if response.status_code != 200:
            print(f"Erreur HTTP {response.status_code}: {response.text}")
            return None
        return response.json().get('result', {}).get('message_id')
    except Exception as e:
        print(f"Une erreur est survenue (send_telegram_photo_bytes) : {e}")
        return None


def edit_telegram_caption(groupid, message_id, caption, buttons=None):
    """
    Édite la LÉGENDE d'un message photo déjà envoyé -- équivalent de
    edit_telegram_message mais pour un message photo (Telegram refuse editMessageText
    sur un message photo, seule sa caption est éditable via editMessageCaption).
    """
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageCaption"
        data = {'chat_id': groupid, 'message_id': message_id, 'caption': caption}
        if buttons is not None:
            data['reply_markup'] = json.dumps(_build_inline_keyboard(buttons))
        response = session.post(url, data=data, verify=False)
        if response.status_code != 200:
            print(f"Erreur HTTP {response.status_code}: {response.text}")
            return False
        return True
    except Exception as e:
        print(f"Une erreur est survenue (edit_telegram_caption) : {e}")
        return False


def edit_telegram_message(groupid, message_id, text, buttons=None):
    """
    Édite un message déjà envoyé -- utilisé après un clic sur bouton pour remplacer le
    texte (et retirer les boutons si `buttons` omis) une fois l'action faite, pour éviter
    qu'un second clic ne redéclenche le même pari.
    """
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText"
        data = {'chat_id': groupid, 'message_id': message_id, 'text': text}
        if buttons is not None:
            data['reply_markup'] = json.dumps(_build_inline_keyboard(buttons))
        response = session.post(url, data=data, verify=False)
        if response.status_code != 200:
            print(f"Erreur HTTP {response.status_code}: {response.text}")
            return False
        return True
    except Exception as e:
        print(f"Une erreur est survenue (edit_telegram_message) : {e}")
        return False


def delete_telegram_message(groupid, message_id):
    """
    Supprime complètement un message déjà envoyé (texte ou photo) -- utilisé après
    "🗑 Supprimer" sur un pari dont le match est passé (cf. SCRIPTS_WATCH/main-1.py) :
    demande utilisateur du 2026-11-08, le pari supprimé ne doit plus rien laisser
    visible dans le chat, contrairement à edit_telegram_message qui remplacerait le
    texte par une confirmation mais laisserait un message en place.
    """
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/deleteMessage"
        data = {'chat_id': groupid, 'message_id': message_id}
        response = session.post(url, data=data, verify=False)
        if response.status_code != 200:
            print(f"Erreur HTTP {response.status_code}: {response.text}")
            return False
        return True
    except Exception as e:
        print(f"Une erreur est survenue (delete_telegram_message) : {e}")
        return False


def edit_telegram_reply_markup(groupid, message_id, buttons):
    """
    Édite UNIQUEMENT le clavier inline d'un message déjà envoyé, texte inchangé --
    utilisé pour retirer un seul bouton précis de la liste /echecs (ex: "Relancer
    #921") dès qu'il est cliqué, sans toucher au texte ni aux autres boutons de la
    liste. `buttons` vide ou None retire le clavier entier.
    """
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageReplyMarkup"
        keyboard = _build_inline_keyboard(buttons) if buttons else {"inline_keyboard": []}
        data = {'chat_id': groupid, 'message_id': message_id, 'reply_markup': json.dumps(keyboard)}
        response = session.post(url, data=data, verify=False)
        if response.status_code != 200:
            print(f"Erreur HTTP {response.status_code}: {response.text}")
            return False
        return True
    except Exception as e:
        print(f"Une erreur est survenue (edit_telegram_reply_markup) : {e}")
        return False


def answer_callback_query(callback_query_id, text=None, show_alert=False):
    """
    Accuse réception d'un clic sur bouton inline -- retire le spinner de chargement côté
    client Telegram. À appeler systématiquement pour CHAQUE callback_query reçu, même
    sans texte (Telegram affiche sinon un sablier indéfiniment sur le bouton cliqué).
    """
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/answerCallbackQuery"
        data = {'callback_query_id': callback_query_id}
        if text:
            data['text'] = text
            data['show_alert'] = show_alert
        session.post(url, data=data, verify=False)
    except Exception as e:
        print(f"Une erreur est survenue (answer_callback_query) : {e}")


def get_updates(offset=None, timeout=30):
    """
    Long-polling getUpdates, filtré aux callback_query uniquement (allowed_updates) --
    les messages normaux du chat admin sont déjà gérés par le client Telethon (compte
    utilisateur, cf. main-1.py my_event_handler) ; les traiter aussi ici ferait doublon.
    Utilise une session éphémère (pas de pool partagé) pour éviter les conflits 409
    liés à la réutilisation d'une connexion TCP stale.
    """
    import requests as _requests
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"
    params = {'timeout': timeout, 'allowed_updates': json.dumps(['callback_query'])}
    if offset is not None:
        params['offset'] = offset
    _session = _requests.Session()
    _session.verify = False
    try:
        response = _session.get(url, params=params, timeout=timeout + 10, verify=False)
    except Exception as e:
        print(f"Une erreur est survenue (get_updates) : {e}")
        return []
    finally:
        _session.close()
    if response.status_code == 409:
        raise RuntimeError(f"getUpdates 409 (instance dupliquée): {response.text}")
    if response.status_code != 200:
        print(f"Erreur HTTP getUpdates {response.status_code}: {response.text}")
        return []
    return response.json().get('result', [])


def send_telegram_group(groupid, message, code):
    try:
        # Utiliser requests directement avec notre session SSL configurée
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        data = {
            'chat_id': groupid,
            'text': message
        }
        response = session.post(url, data=data, verify=False)
        if response.status_code == 200:
            result = response.json()
            message_id = result['result']['message_id']
            codesmessage = open("codesmessage.txt", "a")
            codesmessage.write("\n" + str(code) + ' | ' + str(message_id))
            codesmessage.close()
        else:
            print(f"Erreur HTTP {response.status_code}: {response.text}")
    except Exception as e:
        print(f"Une erreur est survenue : {e}")


def load_ignored_senders():
    """Charge la liste des expéditeurs à ignorer depuis `conf/ignored_senders.txt`.

    Le fichier peut contenir des identifiants numériques ou des usernames (avec ou sans @),
    une entrée par ligne. Les lignes vides et les commentaires (#) sont ignorés.
    Retourne un set de valeurs en minuscules.
    """
    path = os.path.join(config.projectPath, 'conf', 'ignored_senders.txt')
    ignored = set()
    try:
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith('#'):
                        continue
                    ignored.add(s.lstrip('@').lower())
    except Exception as e:
        print(f"Erreur lecture ignored_senders: {e}")
    return ignored


def is_ignored_sender(sender_username: str = None, chat_id: str = None) -> bool:
    """Vérifie si `sender_username` ou `chat_id` fait partie de la liste d'ignore.

    Args:
        sender_username: username Telegram (avec ou sans @)
        chat_id: identifiant de channel/groupe (string ou int)

    Retourne True si l'expéditeur doit être ignoré, False sinon.
    """
    ignored = load_ignored_senders()
    if sender_username:
        key = str(sender_username).lstrip('@').lower()
        if key in ignored:
            return True
    if chat_id is not None:
        if str(chat_id) in ignored:
            return True
    return False
