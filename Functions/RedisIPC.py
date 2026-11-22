import json
import os
import time
from typing import Any, Optional, Iterable, Tuple
import sqlite3

try:
    import redis
except Exception:
    redis = None

# ---------------------------------------------------------------------------
# Schéma de clé Redis : ETAT_<SCRIPT_TYPE> (Hash)
#
# Écriture : set_data('mise', 0.5, '15A')    → HSET ETAT_15A mise 0.5
# Lecture  : get_data('mise', '15A')         → HGET ETAT_15A mise → 0.5
#
# Les valeurs dict/list sont sérialisées en JSON automatiquement.
# ---------------------------------------------------------------------------


_client = None


# ---------------------------------------------------------------------------
# API publique simplifiée
# ---------------------------------------------------------------------------

def set_data(champ: str, valeur: Any, script_type: str) -> bool:
    """
    Écrit un champ dans le Hash Redis ETAT_<SCRIPT_TYPE>.

    Les valeurs dict/list sont sérialisées en JSON automatiquement.
    Pour supprimer un champ, passer valeur=None.

    Args:
        champ (str): Nom du champ (ex: 'mise', 'perte')
        valeur (Any): Valeur à stocker
        script_type (str): Type de script (ex: '15A', '30A')

    Returns:
        bool: True si succès, False si Redis indisponible
    """
    client = get_redis_client()
    if client is None:
        return False
    try:
        key = f"ETAT_{script_type.upper()}"
        if valeur is None:
            client.hdel(key, champ)
            return True
        if isinstance(valeur, (dict, list)):
            raw = json.dumps(valeur)
        else:
            raw = str(valeur)
        client.hset(key, champ, raw)
        return True
    except Exception:
        return False


def get_data(champ: str, script_type: str, default: Any = None) -> Any:
    """
    Lit un champ depuis le Hash Redis ETAT_<SCRIPT_TYPE>.

    Cast automatique :
    - JSON si la valeur commence par '{' ou '['
    - int si la valeur est un entier pur
    - float si la valeur est un nombre décimal
    - str sinon

    Args:
        champ (str): Nom du champ (ex: 'mise', 'perte')
        script_type (str): Type de script (ex: '15A', '30A')
        default (Any): Valeur retournée si le champ est absent ou Redis indisponible

    Returns:
        Any: Valeur castée, ou default
    """
    client = get_redis_client()
    if client is None:
        return default
    try:
        key = f"ETAT_{script_type.upper()}"
        raw = client.hget(key, champ)
        if raw is None:
            return default
        # Désérialisation JSON
        if raw.startswith(('{', '[')):
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return raw
        # Cast numérique
        try:
            if '.' in raw:
                return float(raw)
            return int(raw)
        except ValueError:
            return raw
    except Exception:
        return default


def get_redis_client():
    """Retourne un client Redis singleton. Ne crée pas le client si le package n'est pas installé.

    Configuration via variables d'environnement : REDIS_UNIX_SOCKET (optionnel), REDIS_HOST, REDIS_PORT, REDIS_DB
    """
    # Redis désactivé — forcer utilisation du fallback SQLite uniquement.
    # Cette fonction retourne toujours None pour empêcher tout accès à Redis.
    return None


def bkp_set_loss(script_type: str, loss_value: float, publish: bool = True) -> bool:
    """Stocke la perte pour `script_type` dans Redis (clé PERTE_<SCRIPT>) et optionnellement publie une notification.

    Retourne True si succès.
    """
    client = get_redis_client()
    if client is None:
        return False
    try:
        try:
            import config
        except Exception:
            config = None

        key = f"PERTE_{str(script_type).upper()}"
        # Logging diagnostic
        config.log(f"[RedisIPC] set_loss key={key} value={loss_value}", 'debug')
        # utiliser pipeline pour rapidité si on publie
        if publish:
            pipe = client.pipeline()
            pipe.set(key, float(loss_value))
            pipe.publish('perte_updates', f"{key}:{loss_value}")
            pipe.execute()
        else:
            client.set(key, float(loss_value))
        # Log success
        config.log(f"[RedisIPC] set_loss success key={key}", 'debug')
        return True
    except Exception:
        try:
            import traceback
            err = traceback.format_exc()
            config.log(f"[RedisIPC] set_loss error for key={key}: {err}", 'error')
        except Exception:
            pass
        return False


def bkp_get_loss(script_type: str, default: float = 0.0) -> float:
    """Lit la perte depuis Redis. Retourne `default` en cas d'erreur ou d'absence."""
    client = get_redis_client()
    if client is None:
        return float(default)
    try:
        try:
            import config
        except Exception:
            config = None

        key = f"PERTE_{str(script_type).upper()}"
        val = client.get(key)
        # Logging diagnostic
        config.log(f"[RedisIPC] get_loss key={key} raw={val}", 'debug')
        if val is None:
            return float(default)
        return float(val)
    except Exception:
        try:
            import traceback
            err = traceback.format_exc()
            config.log(f"[RedisIPC] get_loss error for key={key}: {err}", 'error')
        except Exception:
            pass
        return float(default)


def publish_update(channel: str, message: str) -> bool:
    client = get_redis_client()
    if client is None:
        return False
    try:
        client.publish(channel, message)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# État complet d'un script — lecture / écriture / chargement dans config
# ---------------------------------------------------------------------------

def sauvegarder_etat(script_type: str) -> bool:
    """
    Sauvegarde l'état courant du script depuis le module config vers Redis.
    Remplace config.save_variables() + config.switchScript() pour un script donné.

    Clé Redis : Hash ETAT_<SCRIPT_TYPE>

    Args:
        script_type (str): Type de script (ex: '15A', '30A', '300')

    Returns:
        bool: True si la sauvegarde a réussi
    """
    client = get_redis_client()
    if client is None:
        return False
    try:
        import config
        key = f"ETAT_{script_type.upper()}"
        validated_bet_json = json.dumps(
            config.validated_bet if isinstance(config.validated_bet, dict) else {}
        )
        champs = {
            "mise":           str(config.mise),
            "perte":          str(config.perte),
            "wantwin":        str(config.wantwin),
            "increment":      str(config.increment),
            "gain":           str(config.gain),
            "netprofit":      str(config.netprofit),
            "cote":           str(config.cote),
            "rattrape_perte": str(config.rattrape_perte),
            "looking_game":   str(config.looking_game if config.looking_game else 0),
            "placed_game":    str(config.placed_game if config.placed_game else 0),
            "saved_score":    str(config.saved_score if config.saved_score else ""),
            "win_type":       str(config.win_type),
            "result":         str(config.result if config.result else ""),
            "error":          "true" if config.error else "false",
            "validated_bet":  validated_bet_json,
            # Rétrocompatibilité : PERTE_<SCRIPT> mis à jour en même temps
        }
        pipe = client.pipeline()
        pipe.hset(key, mapping=champs)
        # Mise à jour de la clé PERTE_<SCRIPT> pour rétrocompatibilité
        pipe.set(f"PERTE_{script_type.upper()}", str(config.perte))
        pipe.execute()
        return True
    except Exception:
        return False


def charger_etat(script_type: str) -> bool:
    """
    Charge l'état d'un script depuis Redis vers le module config.
    Remplace config.switchScript() + config.init_variable() pour un script donné.

    Si la clé Redis n'existe pas (premier lancement), ne touche pas config.

    Args:
        script_type (str): Type de script (ex: '15A', '30A', '300')

    Returns:
        bool: True si un état a été trouvé et chargé, False si absent de Redis
    """
    client = get_redis_client()
    if client is None:
        return False
    try:
        import config
        key = f"ETAT_{script_type.upper()}"
        champs = client.hgetall(key)
        if not champs:
            return False

        # Application des valeurs dans config avec cast automatique
        _appliquer_champ(champs, "mise",           float, lambda v: setattr(config, "mise", v))
        _appliquer_champ(champs, "perte",          float, lambda v: setattr(config, "perte", v))
        _appliquer_champ(champs, "wantwin",        float, lambda v: setattr(config, "wantwin", v))
        _appliquer_champ(champs, "increment",      float, lambda v: setattr(config, "increment", v))
        _appliquer_champ(champs, "gain",           float, lambda v: setattr(config, "gain", v))
        _appliquer_champ(champs, "netprofit",      float, lambda v: setattr(config, "netprofit", v))
        _appliquer_champ(champs, "cote",           float, lambda v: setattr(config, "cote", v))
        _appliquer_champ(champs, "rattrape_perte", int,   lambda v: setattr(config, "rattrape_perte", v))
        _appliquer_champ(champs, "looking_game",   int,   lambda v: setattr(config, "looking_game", v))
        _appliquer_champ(champs, "placed_game",    int,   lambda v: setattr(config, "placed_game", v))
        _appliquer_champ(champs, "saved_score",    str,   lambda v: setattr(config, "saved_score", v or False))
        _appliquer_champ(champs, "win_type",       str,   lambda v: setattr(config, "win_type", v))
        _appliquer_champ(champs, "result",         str,   lambda v: setattr(config, "result", v or False))

        if "error" in champs:
            config.error = champs["error"].lower() == "true"

        if "validated_bet" in champs:
            try:
                config.validated_bet = json.loads(champs["validated_bet"])
            except (json.JSONDecodeError, TypeError):
                config.validated_bet = {}

        # Mise à jour du scriptType actif
        config.scriptType = script_type
        return True
    except Exception:
        return False


def lire_etat(script_type: str) -> dict[str, Any]:
    """
    Lit l'état d'un script depuis Redis sans l'appliquer dans config.
    Utile pour inspecter l'état d'un script sans changer le contexte global.

    Args:
        script_type (str): Type de script

    Returns:
        dict: État du script avec les valeurs castées, ou {} si absent
    """
    client = get_redis_client()
    if client is None:
        return {}
    try:
        key = f"ETAT_{script_type.upper()}"
        champs = client.hgetall(key)
        if not champs:
            return {}

        # Cast automatique via get_data() pour chaque champ présent
        etat: dict[str, Any] = {}
        for champ in champs:
            etat[champ] = get_data(champ, script_type, default=champs[champ])
        return etat
    except Exception:
        return {}


def reinitialiser_etat(script_type: str) -> bool:
    """
    Supprime l'état d'un script dans Redis (équivalent d'un reset complet).

    Args:
        script_type (str): Type de script

    Returns:
        bool: True si suppression réussie
    """
    client = get_redis_client()
    if client is None:
        return False
    try:
        pipe = client.pipeline()
        pipe.delete(f"ETAT_{script_type.upper()}")
        pipe.delete(f"PERTE_{script_type.upper()}")
        pipe.execute()
        return True
    except Exception:
        return False


def _appliquer_champ(
    champs: dict,
    nom: str,
    cast: type,
    setter,
) -> None:
    """
    Applique un champ Redis dans config via le setter fourni, avec gestion d'erreur silencieuse.

    Args:
        champs (dict): Résultat de hgetall Redis
        nom (str): Nom du champ
        cast (type): Type de cast (float, int, str)
        setter: Fonction lambda qui écrit dans config
    """
    if nom in champs:
        try:
            setter(cast(champs[nom]))
        except (ValueError, TypeError):
            pass  # Valeur invalide — on garde la valeur actuelle de config





# ---------------------------------------------------------------------------
# Fallback SQLite implementations (utilitaire temporaire quand Redis est HS)
# Ces fonctions écrivent/lecturent dans une petite BDD SQLite locale pour
# ne pas perturber le reste du code pendant le dépannage de Redis.
# ---------------------------------------------------------------------------


def _get_sqlite_conn() -> sqlite3.Connection:
    """
    Retourne une connexion SQLite vers le fichier de fallback.

    Le fichier se trouve au niveau du projet (un dossier au-dessus de ce module)
    pour être facilement accessible par les autres scripts.
    """
    db_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'redis_fallback.sqlite'))
    conn = sqlite3.connect(db_path, timeout=5)
    conn.execute("PRAGMA foreign_keys = ON")
    # Créer la table si nécessaire
    conn.execute(
        "CREATE TABLE IF NOT EXISTS perte (script_type TEXT PRIMARY KEY, loss REAL NOT NULL DEFAULT 0.0, matchname TEXT DEFAULT '')"
    )
    # S'assurer que la colonne matchname existe (ALTER si base existante plus ancienne) —
    # nécessaire pour filtrer get_total_loss/deduct_largest par match et éviter de
    # comparer/rattraper des pertes entre matchs différents tournant en parallèle.
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(perte)").fetchall()]
        if 'matchname' not in cols:
            conn.execute("ALTER TABLE perte ADD COLUMN matchname TEXT DEFAULT ''")
    except Exception:
        pass
    # Table pour état de running (1 = running, 0 = stopped) avec matchname
    conn.execute(
        "CREATE TABLE IF NOT EXISTS running (script_type TEXT PRIMARY KEY, is_running INTEGER NOT NULL DEFAULT 0, matchname TEXT DEFAULT '')"
    )
    # S'assurer que la colonne matchname existe (ALTER si base existante plus ancienne)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(running)").fetchall()]
        if 'matchname' not in cols:
            conn.execute("ALTER TABLE running ADD COLUMN matchname TEXT DEFAULT ''")
    except Exception:
        pass
    # Table pour les gains globaux par script type
    conn.execute(
        "CREATE TABLE IF NOT EXISTS gain (script_type TEXT PRIMARY KEY, gain REAL NOT NULL DEFAULT 0.0)"
    )
    # Score partagé du match courant (une ligne par match), pour que les différents
    # process (15V1, 15V2, 1530A_V2...) qui suivent le même match s'accordent sur un
    # seul historique de points au lieu de chacun tenir sa propre copie en mémoire —
    # cf. AUDIT_MARTINGALE_TENNIS.md §4/§7 (risque de désynchronisation inter-process).
    conn.execute(
        "CREATE TABLE IF NOT EXISTS match_score ("
        "matchname TEXT PRIMARY KEY, score TEXT NOT NULL, set_actuel TEXT DEFAULT '', "
        "jeu_actuel TEXT DEFAULT '', numero_point INTEGER NOT NULL DEFAULT 0, "
        "vainqueur_point INTEGER DEFAULT 0, source TEXT DEFAULT '', updated_at REAL DEFAULT 0.0"
        ")"
    )
    # Réglages partagés entre process (ex: devMode, basculable depuis dashboard.py sans
    # redémarrer un bot déjà lancé — cf. config.refresh_dev_mode).
    conn.execute(
        "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    # Historique des récupérations de perte entre scriptTypes (cf. deduct_largest) --
    # jusqu'ici ces mouvements n'existaient que dans les logs texte de chaque script,
    # impossible de voir d'un coup d'œil qui a emprunté combien à qui (demandé le
    # 2026-11-20, suivi ajouté au dashboard).
    conn.execute(
        "CREATE TABLE IF NOT EXISTS perte_mouvements ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp REAL NOT NULL, "
        "borrower_script_type TEXT, borrower_matchname TEXT, "
        "source_script_type TEXT, source_matchname TEXT, "
        "perte_avant REAL, deduit REAL, reste REAL"
        ")"
    )
    # Plafonne l'emprunt croisé 15V1<->15V2 (entre eux UNIQUEMENT, pas vers les autres
    # scriptTypes) à 2 fois par jeu -- demandé le 2026-11-20 après un cas réel où 15V1
    # enchaînait les WIN tout en empruntant des montants croissants à 15V2 (bug séparé
    # dans Functions_15V1.py qui relance une récupération après CHAQUE gain tant que
    # l'objectif global n'est pas atteint, pas seulement après une perte). Le compteur
    # est par match, réinitialisé dès que le jeu change.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS cross15v_recovery (matchname TEXT PRIMARY KEY, jeu INTEGER, count INTEGER)"
    )
    return conn


def _cross15v_recovery_count(matchname, jeu) -> int:
    """Nombre de fois où 15V1/15V2 ont déjà emprunté l'un à l'autre sur CE jeu précis."""
    try:
        conn = _get_sqlite_conn()
        row = conn.execute(
            "SELECT jeu, count FROM cross15v_recovery WHERE matchname = ?", (str(matchname),)
        ).fetchone()
        conn.close()
        if row is None or int(row[0]) != int(jeu):
            return 0
        return int(row[1])
    except Exception:
        return 0


def _cross15v_recovery_increment(matchname, jeu) -> None:
    """Incrémente (ou réinitialise si le jeu a changé) le compteur d'emprunt croisé 15V1/15V2."""
    try:
        current = _cross15v_recovery_count(matchname, jeu)
        conn = _get_sqlite_conn()
        conn.execute(
            "INSERT INTO cross15v_recovery (matchname, jeu, count) VALUES (?, ?, ?) "
            "ON CONFLICT(matchname) DO UPDATE SET jeu=excluded.jeu, count=excluded.count",
            (str(matchname), int(jeu), current + 1)
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def _record_perte_mouvement(borrower_script_type, borrower_matchname, source_script_type,
                             source_matchname, perte_avant, deduit, reste):
    """Trace un emprunt de perte (cf. deduct_largest) pour l'onglet 'Mouvements' du dashboard."""
    try:
        conn = _get_sqlite_conn()
        conn.execute(
            "INSERT INTO perte_mouvements (timestamp, borrower_script_type, borrower_matchname, "
            "source_script_type, source_matchname, perte_avant, deduit, reste) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (time.time(), borrower_script_type, borrower_matchname, source_script_type,
             source_matchname, perte_avant, deduit, reste),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def get_dev_mode(default: bool = True) -> bool:
    """Lit config.devMode depuis la table settings (écrite par le dashboard)."""
    try:
        conn = _get_sqlite_conn()
        row = conn.execute("SELECT value FROM settings WHERE key='devMode'").fetchone()
        conn.close()
        if row is None:
            return default
        return row[0] == '1'
    except Exception:
        return default


def set_account_balance(value: float) -> bool:
    """
    Écrit le solde 1xBet le plus récent connu dans la table settings, avec l'horodatage
    de la lecture -- n'importe quel bot peut le lire sur sa page (cf. getState().balance,
    1xbet.js) et le publier ici ; le dashboard lit juste la dernière valeur connue, peu
    importe quel script l'a rapportée (demandé le 2026-11-20).
    """
    try:
        conn = _get_sqlite_conn()
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('account_balance', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps({'value': value, 'ts': time.time()}),)
        )
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def get_account_balance():
    """Dernier solde 1xBet connu (valeur, âge en secondes) ou (None, None) si jamais publié."""
    try:
        conn = _get_sqlite_conn()
        row = conn.execute("SELECT value FROM settings WHERE key='account_balance'").fetchone()
        conn.close()
        if row is None:
            return None, None
        data = json.loads(row[0])
        return data.get('value'), time.time() - data.get('ts', 0)
    except Exception:
        return None, None


def set_dev_mode(value: bool) -> bool:
    """Écrit devMode dans la table settings ; les bots en cours le relisent sous 2s."""
    try:
        conn = _get_sqlite_conn()
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('devMode', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ('1' if value else '0',)
        )
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def set_account_balance(value: float) -> bool:
    """
    Écrit le solde du compte 1xBet (lu depuis la page par 1xbet.js::getState, via
    BridgeAdapter.bridge_get_balance) dans la table settings -- n'importe quel bot actif
    qui tombe sur la page le rafraîchit, pas besoin d'un process dédié. Le dashboard
    (process séparé, pas d'accès au navigateur) lit cette valeur pour l'afficher.
    """
    try:
        conn = _get_sqlite_conn()
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('account_balance', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps({'value': value, 'ts': time.time()}),)
        )
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def get_account_balance():
    """Retourne (solde, âge_en_secondes) ou (None, None) si jamais écrit."""
    try:
        conn = _get_sqlite_conn()
        row = conn.execute("SELECT value FROM settings WHERE key='account_balance'").fetchone()
        conn.close()
        if row is None:
            return None, None
        data = json.loads(row[0])
        return data.get('value'), time.time() - data.get('ts', 0)
    except Exception:
        return None, None


def _martingale_legs_key(script_type: str) -> str:
    return f"martingale_legs:{str(script_type).upper()}"


def get_martingale_legs(script_type: str) -> list:
    """
    Lit l'historique des jeux déjà joués dans la séquence martingale en cours
    pour `script_type` (table settings, clé martingale_legs:<SCRIPT_TYPE>) --
    persisté (pas juste en mémoire process) pour qu'un redémarrage en pleine
    séquence ne perde pas les jeux déjà joués (cf. MartingaleSequence.py).
    """
    try:
        conn = _get_sqlite_conn()
        row = conn.execute(
            "SELECT value FROM settings WHERE key=?", (_martingale_legs_key(script_type),)
        ).fetchone()
        conn.close()
        if row is None:
            return []
        return json.loads(row[0])
    except Exception:
        return []


def append_martingale_leg(script_type: str, leg: dict) -> bool:
    """Ajoute un jeu à l'historique persisté de la séquence martingale en cours."""
    try:
        key = _martingale_legs_key(script_type)
        conn = _get_sqlite_conn()
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        legs = json.loads(row[0]) if row else []
        legs.append(leg)
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(legs))
        )
        conn.commit()
        conn.close()
        return True
    except Exception:
        try:
            import config
            config.log(f"[RedisIPC] append_martingale_leg error for {script_type}", 'error')
        except Exception:
            pass
        return False


def clear_martingale_legs(script_type: str) -> bool:
    """Vide l'historique persisté -- appelé une fois la séquence martingale conclue (gain ou abandon)."""
    try:
        conn = _get_sqlite_conn()
        conn.execute("DELETE FROM settings WHERE key=?", (_martingale_legs_key(script_type),))
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def _est_transition_evolutive(ancien_set, ancien_jeu, ancien_numero_point, nouveau_set, nouveau_jeu, nouveau_numero_point) -> bool:
    """
    Détermine si une nouvelle observation de score représente une réelle progression
    du match plutôt qu'une régression/duplication (score corrigé, lecture erronée).

    Un changement de set ou de jeu est toujours considéré comme une progression (le
    numéro de point interne repart de 0 dans un nouveau jeu, donc il ne peut pas être
    comparé directement). Dans le même jeu, seul un numero_point strictement croissant
    est accepté.
    """
    if str(nouveau_set) != str(ancien_set) or str(nouveau_jeu) != str(ancien_jeu):
        return True
    try:
        return int(nouveau_numero_point) > int(ancien_numero_point)
    except Exception:
        return False


def try_claim_score_update(
    matchname: str,
    score: str,
    numero_point: int = 0,
    set_actuel: str = '',
    jeu_actuel: str = '',
    vainqueur_point: int = 0,
    source: str = 'dom',
) -> Tuple[bool, Optional[dict]]:
    """
    Tente d'enregistrer une transition de score pour `matchname` dans la table
    partagée `match_score`, en ne l'acceptant que si elle est évolutive (nouveau jeu/
    set, ou numero_point strictement croissant dans le même jeu).

    Plusieurs process (un par script_type ou groupe de script_types) peuvent appeler
    cette fonction pour le même match en parallèle, que le changement ait été détecté
    via le DOM du bookmaker ou via le hint Sofascore. Le premier appel dont la
    transition est évolutive "gagne" : son écriture devient la référence partagée que
    tous les autres process adopteront ensuite (au lieu de chacun tenir sa propre copie
    divergente en mémoire).

    Returns:
        (gagné, etat_courant) où `gagné` est True si CET appel a effectivement écrit
        la nouvelle valeur (c'est donc lui qui doit poursuivre son traitement normal :
        enregistrement local + logique de pari), et `etat_courant` est un dict
        {score, set_actuel, jeu_actuel, numero_point, vainqueur_point, source} reflétant
        l'état faisant foi après l'appel (que celui-ci ait gagné ou non) — à utiliser
        pour resynchroniser l'état local en cas de défaite (transition déjà traitée
        par un autre process, ou par ce même process lors d'un tour précédent).
    """
    try:
        key = str(matchname) if matchname else 'GLOBAL'
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT score, set_actuel, jeu_actuel, numero_point, vainqueur_point, source, updated_at "
            "FROM match_score WHERE matchname = ?",
            (key,),
        )
        row = cur.fetchone()

        # Une ligne périmée (match terminé depuis longtemps, matchname réutilisé --
        # même slug tronqué à 3 tokens ou mêmes joueurs rejoués plus tard) est traitée
        # comme absente : sans ça, un vieux jeu/set plus "avancé" numériquement gagnait
        # toujours face à un nouveau match qui repart légitimement de 0, corrompant son
        # jeu_actuel/set_actuel dès la première transition (constaté le 2026-11-12 sur
        # kozlov-braden-shick : ligne vieille de 6 jours, set=1/jeu=2, adoptée par le
        # nouveau match alors qu'il était réellement à 0:0).
        _STALE_SCORE_MAX_AGE_S = 6 * 3600  # 6h, largement au-dessus d'un match normal
        if row is not None and (time.time() - float(row[6] or 0)) > _STALE_SCORE_MAX_AGE_S:
            row = None

        if row is None:
            # Premier enregistrement pour ce match (ou ligne périmée écrasée) : on gagne.
            cur.execute(
                "INSERT INTO match_score "
                "(matchname, score, set_actuel, jeu_actuel, numero_point, vainqueur_point, source, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(matchname) DO UPDATE SET score=excluded.score, set_actuel=excluded.set_actuel, "
                "jeu_actuel=excluded.jeu_actuel, numero_point=excluded.numero_point, "
                "vainqueur_point=excluded.vainqueur_point, source=excluded.source, updated_at=excluded.updated_at",
                (key, str(score), str(set_actuel), str(jeu_actuel), int(numero_point), int(vainqueur_point),
                 str(source), time.time()),
            )
            gagne = True
            conn.commit()
        else:
            ancien_score, ancien_set, ancien_jeu, ancien_numero_point, _, _, _ = row
            evolutif = _est_transition_evolutive(
                ancien_set, ancien_jeu, ancien_numero_point, set_actuel, jeu_actuel, numero_point
            )
            if not evolutif:
                gagne = False
            else:
                # CAS : n'écrase que si personne n'a modifié la ligne depuis notre lecture.
                cur.execute(
                    "UPDATE match_score SET score=?, set_actuel=?, jeu_actuel=?, numero_point=?, "
                    "vainqueur_point=?, source=?, updated_at=? "
                    "WHERE matchname=? AND set_actuel=? AND jeu_actuel=? AND numero_point=?",
                    (str(score), str(set_actuel), str(jeu_actuel), int(numero_point), int(vainqueur_point),
                     str(source), time.time(), key, ancien_set, ancien_jeu, ancien_numero_point),
                )
                gagne = cur.rowcount == 1
                conn.commit()

        cur.execute(
            "SELECT score, set_actuel, jeu_actuel, numero_point, vainqueur_point, source "
            "FROM match_score WHERE matchname = ?",
            (key,),
        )
        etat = cur.fetchone()
        conn.close()

        etat_courant = None
        if etat:
            etat_courant = {
                'score': etat[0], 'set_actuel': etat[1], 'jeu_actuel': etat[2],
                'numero_point': etat[3], 'vainqueur_point': etat[4], 'source': etat[5],
            }
        return gagne, etat_courant
    except Exception as e:
        try:
            import config
            config.log(f"[RedisIPC] try_claim_score_update error for {matchname}: {e}", 'error')
        except Exception:
            pass
        # En cas d'erreur, ne pas bloquer le bot : laisser le process traiter la
        # transition localement comme s'il avait gagné (comportement historique
        # avant l'introduction de cette table partagée).
        return True, None


def get_match_score(matchname: str) -> Optional[dict]:
    """Lit l'état de score partagé (sans le modifier) pour `matchname`, ou None si absent."""
    try:
        key = str(matchname) if matchname else 'GLOBAL'
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT score, set_actuel, jeu_actuel, numero_point, vainqueur_point, source "
            "FROM match_score WHERE matchname = ?",
            (key,),
        )
        row = cur.fetchone()
        conn.close()
        if not row:
            return None
        return {
            'score': row[0], 'set_actuel': row[1], 'jeu_actuel': row[2],
            'numero_point': row[3], 'vainqueur_point': row[4], 'source': row[5],
        }
    except Exception:
        return None


def set_loss(script_type: str, loss_value: float, matchname: str = None, publish: bool = True) -> bool:
    """
    Sauvegarde la perte pour `script_type` dans la BDD SQLite de secours.

    Args:
        matchname (str): identifiant du match courant (ex: config.newmatch), utilisé
            pour permettre à `get_total_loss`/`deduct_largest` de filtrer par match.
            Si omis, le matchname déjà enregistré pour ce script_type est conservé.

    Si Redis est disponible, la valeur est également propagée via `bkp_set_loss`.
    """
    try:
        try:
            import config
        except Exception:
            config = None

        st = str(script_type).upper()
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        if matchname is None:
            cur.execute("SELECT matchname FROM perte WHERE script_type = ?", (st,))
            row = cur.fetchone()
            matchname = row[0] if row and row[0] is not None else ''
        cur.execute(
            "REPLACE INTO perte (script_type, loss, matchname) VALUES (?, ?, ?)",
            (st, float(loss_value), str(matchname)),
        )
        conn.commit()
        conn.close()

        if config:
            config.log(f"[RedisIPC] sqlite set_loss {st}={loss_value}", 'debug')
        return True
    except Exception:
        try:
            import traceback
            err = traceback.format_exc()
            if 'config' in locals() and config:
                config.log(f"[RedisIPC] sqlite set_loss error for {script_type}: {err}", 'error')
        except Exception:
            pass
        return False


def get_loss(script_type: str, default: float = 0.0) -> float:
    """
    Lit la perte pour `script_type` depuis Redis si disponible, sinon depuis SQLite.
    """
    import config
    try:
        st = str(script_type).upper()
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        cur.execute("SELECT loss FROM perte WHERE script_type = ?", (st,))
        row = cur.fetchone()
        conn.close()
        if not row:
            return float(default)
        config.log(f"[RedisIPC] sqlite get_loss {st}={row[0]}", 'debug')
        return float(row[0])
    except Exception as e:
        # Ne pas masquer silencieusement une vraie panne SQLite (fichier corrompu,
        # verrou...) derrière un simple retour par défaut : le moteur martingale
        # pourrait repartir de perte=0 alors que la perte réelle existe toujours en
        # base mais n'a pas pu être lue (cf. AUDIT_MARTINGALE_TENNIS.md §6).
        try:
            config.log(f"[RedisIPC] sqlite get_loss error for {script_type}: {e}", 'error')
        except Exception:
            pass
        return float(default)


def any_loss_exists(script_type: str) -> bool:
    """
    Vérifie si une perte existe sauf pour `script_type` dans SQLite.

    Retourne True si une perte est trouvée (même 0.0), False si aucune entrée.
    """
    try:
        st = str(script_type).upper()
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM perte")
        row = cur.fetchone()
        conn.close()
        return bool(row)
    except Exception as e:
        try:
            import config
            config.log(f"[RedisIPC] sqlite any_loss_exists error for {script_type}: {e}", 'error')
        except Exception:
            pass
        return False


def list_active_losses() -> list:
    """
    Liste tous les script_type ayant actuellement une perte non nulle en base (SQLite
    de secours, table `perte`) -- utilisé par la commande Telegram /perte_globale pour
    afficher les pertes en cours des scripts martingale, en plus de la perte globale
    40A (cf. SCRIPTS_WATCH/main-1.py, send_global_perte).

    Retourne une liste de tuples (script_type, loss, matchname, is_active), triée par
    perte décroissante. is_active (bool) : vrai si ce script_type est encore marqué
    running=1 SUR CE MÊME MATCH (table running) -- sinon la perte est abandonnée
    (le process propriétaire est reparti sur un autre match ou s'est arrêté), personne
    ne viendra jamais la recouvrir (même distinction que get_total_loss(only_active=True),
    affichée ici pour ne pas laisser croire qu'une perte orpheline est "en cours" --
    signalé le 2026-11-08 sur 015/ferrari-michele-mecarelli). Liste vide si aucune
    perte en cours ou en cas d'erreur.
    """
    try:
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT perte.script_type, perte.loss, perte.matchname, "
            "(running.is_running IS NOT NULL AND running.is_running = 1) AS is_active "
            "FROM perte LEFT JOIN running "
            "ON running.script_type = perte.script_type AND running.matchname = perte.matchname "
            "WHERE perte.loss != 0 ORDER BY perte.loss DESC"
        )
        rows = cur.fetchall()
        conn.close()
        return [(r[0], float(r[1]), r[2] or '', bool(r[3])) for r in rows]
    except Exception as e:
        try:
            import config
            config.log(f"[RedisIPC] sqlite list_active_losses error: {e}", 'error')
        except Exception:
            pass
        return []


def deduct_largest(matchname: str = None) -> Optional[tuple]:
    """
    Retourne la perte la plus grande stockée dans SQLite sans la modifier.
    Exclut les script_types 15V1 et 15V2 (jamais rattrapés par ce mécanisme),
    SAUF l'un envers l'autre quand la perte GLOBALE (somme de TOUS les
    scriptTypes, tous matchs confondus) dépasse 15€ -- 15V1 peut alors
    emprunter à 15V2 (et inversement), mais toujours pas à lui-même. Le
    déclencheur est la perte globale, pas la perte propre de l'emprunteur
    (corrigé le 2026-11-09 : la première version ne regardait que la perte
    du script appelant, qui peut rester petite -- ex: 15V1 à 6.87€ -- alors
    que 15V2 a 345€ de perte non récupérée sur le même match ; la perte
    globale, elle, dépasse largement 15€ dans ce cas). Une fois 15V2 (ou
    15V1) éligible, c'est toujours la plus grosse perte disponible tous
    scripts confondus qui est choisie (ORDER BY loss DESC), pas forcément
    15V1/15V2 lui-même. En dessous de 15€ de perte globale, ou pour tout
    autre scriptType (1530A/456P), le comportement reste inchangé : 15V1/
    15V2 restent hors du pool empruntable.

    Args:
        matchname (str): si fourni, cherche d'abord une perte sur CE match. Si
            aucune n'existe, replie sur la plus grosse perte parmi les AUTRES
            matchs actuellement EN COURS (au moins un scriptType avec
            running=1 dessus, cf. table `running`) -- jamais sur un match
            abandonné/stale qui ne sera plus jamais rejoué (demandé le
            2026-11-06 : auparavant une perte réelle sur un autre match actif
            en parallèle n'était jamais récupérée, cf. Carlos Alcaraz/Bueno
            Lautaro Midon pendant que ~100€ de perte traînaient sur
            hance-aidan-mchugh, activement en cours sur 1530A/4P6P au même
            moment). Si `matchname` est omis, comportement historique :
            recherche tous matchs confondus sans distinction actif/stale.

    Returns:
        tuple: `(script_type, perte)` de l'entrée avec la plus grande perte,
               ou None si aucune perte positive n'existe.
    """
    # Réactivé le 2026-11-20, mais désormais plafonné à 2 emprunts croisés 15V1<->15V2
    # PAR JEU (demande explicite de l'utilisateur, suite à un cas réel où 15V1
    # enchaînait les WIN tout en empruntant des montants croissants à 15V2 -- bug
    # séparé dans Functions_15V1.py qui relance une récupération après CHAQUE gain
    # tant que l'objectif global n'est pas atteint, pas seulement après une perte.
    # Ce plafond limite les dégâts de CE bug précis sans attendre son vrai correctif,
    # et reste une protection utile même une fois corrigé). Compteur par match,
    # remis à 0 dès que le jeu change -- cf. _cross15v_recovery_count/_increment.
    _CROSS_15V_ENABLED = False
    _CROSS_15V_THRESHOLD = 30.0
    _CROSS_15V_MAX_PER_JEU = 2
    exclude = {'15V1', '15V2'}
    _cross15v_eligible = False
    try:
        import config
        caller = getattr(config, 'scriptType', None)
        _jeu_actuel = getattr(config, 'jeu_actuel', None)
        if (_CROSS_15V_ENABLED and caller in ('15V1', '15V2') and _jeu_actuel is not None
                and get_total_loss() > _CROSS_15V_THRESHOLD
                and _cross15v_recovery_count(matchname, _jeu_actuel) < _CROSS_15V_MAX_PER_JEU):
            exclude.discard('15V2' if caller == '15V1' else '15V1')
            _cross15v_eligible = True
    except Exception:
        pass
    exclude_tuple = tuple(exclude)
    placeholders = ','.join('?' for _ in exclude_tuple)
    try:
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        fallback_used = False
        if matchname is not None:
            cur.execute(
                f"SELECT script_type, loss, matchname FROM perte WHERE matchname = ? AND script_type NOT IN ({placeholders}) AND loss > 0 ORDER BY loss DESC LIMIT 1",
                (str(matchname),) + exclude_tuple,
            )
            row = cur.fetchone()
            if not row:
                fallback_used = True
                cur.execute(
                    "SELECT script_type, loss, matchname FROM perte "
                    f"WHERE matchname != ? AND matchname != '' AND script_type NOT IN ({placeholders}) AND loss > 0 "
                    "AND matchname IN (SELECT DISTINCT matchname FROM running WHERE is_running = 1 AND matchname != '') "
                    "ORDER BY loss DESC LIMIT 1",
                    (str(matchname),) + exclude_tuple,
                )
                row = cur.fetchone()
        else:
            cur.execute(
                f"SELECT script_type, loss, matchname FROM perte WHERE script_type NOT IN ({placeholders}) ORDER BY loss DESC LIMIT 1",
                exclude_tuple,
            )
            row = cur.fetchone()
        conn.close()
        if not row:
            try:
                import config
                config.log(f"[RedisIPC] deduct_largest: aucune perte trouvée (matchname={matchname}, autres matchs en cours inclus={fallback_used})", 'warning')
                # log ce qui est réellement dans la table pour diagnostic
                conn2 = _get_sqlite_conn()
                rows_all = conn2.execute("SELECT script_type, loss, matchname FROM perte").fetchall()
                conn2.close()
                config.log(f"[RedisIPC] perte table: {rows_all}", 'warning')
            except Exception:
                pass
            return 0
        if fallback_used:
            try:
                import config
                config.log(f"[RedisIPC] deduct_largest: aucune perte sur {matchname}, repli sur {row[0]}={row[1]} (autre match en cours)", 'warning')
            except Exception:
                pass

        script_type, val, source_matchname = row
        try:
            valf = float(val)
        except Exception:
            valf = 0.0

        if valf <= 0:
            try:
                import config
                config.log(f"[RedisIPC] deduct_largest: {script_type} loss={valf} (≤0, ignoré, matchname={matchname})", 'warning')
            except Exception:
                pass
            return 0

        # 15V1/15V2 : taux de récupération à deux paliers selon la perte GLOBALE
        # (tous scripts confondus) -- 100% tant qu'elle reste sous 15€ (rattraper
        # vite pour continuer sur le match), puis redescend au-dessus (freiner la
        # croissance des mises une fois que ça devient significatif, martingale au
        # niveau du point donc un emprunt trop agressif grossirait les mises de façon
        # disproportionnée par rapport à leur propre cycle). Taux différencié par
        # scriptType au-dessus du seuil depuis le 2026-11-19 (demande explicite de
        # l'utilisateur) : 15V2 récupère plus agressivement (50%) que 15V1 (30%,
        # inchangé depuis le 2026-11-10).
        try:
            import config
            is_15v = getattr(config, 'scriptType', None) in ('15V1', '15V2')
        except Exception:
            is_15v = False

        if is_15v:
            # `caller` déjà résolu plus haut (config.scriptType, utilisé pour
            # l'éligibilité à l'emprunt croisé) -- même valeur ici.
            if get_total_loss() >= _CROSS_15V_THRESHOLD:
                _rate = 0.50 if caller == '15V2' else 0.30
            else:
                _rate = 1.0
            deducted = round(valf * _rate, 8)
            new_val = round(valf - deducted, 8)
        elif valf > 1.0:
            deducted = round(valf * 0.50, 8)
            new_val = round(valf - deducted, 8)
        else:
            deducted = valf
            new_val = 0.0

        try:
            import config
            if is_15v:
                # Demandé le 2026-11-11 : rendre bien visible sur quel scriptType
                # 15V1/15V2 viennent de récupérer de la perte (majuscules + couleur,
                # contrairement au log normal 'info' des autres récupérations).
                caller_up = str(caller).upper()
                config.log(
                    f"[REDISIPC] {caller_up} RECUPERE SA PERTE SUR {script_type.upper()}: "
                    f"PERTE={valf} DEDUIT={deducted} RESTE={new_val}",
                    'purple', False,
                )
            else:
                config.log(f"[RedisIPC] sqlite deduct_largest {script_type}: perte={valf} déduit={deducted} reste={new_val}", 'info')
        except Exception:
            pass
        try:
            import config
            _record_perte_mouvement(
                borrower_script_type=getattr(config, 'scriptType', None),
                borrower_matchname=matchname,
                source_script_type=script_type,
                source_matchname=source_matchname,
                perte_avant=valf,
                deduit=deducted,
                reste=new_val,
            )
        except Exception:
            pass
        if _cross15v_eligible and script_type in ('15V1', '15V2'):
            # La source choisie est bien l'autre 15V (et pas, par ex., 300/015 qui avait
            # la plus grosse perte à ce moment-là malgré l'éligibilité) -- ne compter
            # dans le plafond par jeu QUE les emprunts réellement 15V1<->15V2 entre eux.
            try:
                import config
                _cross15v_recovery_increment(matchname, getattr(config, 'jeu_actuel', None))
            except Exception:
                pass
        set_loss(script_type, new_val)
        return deducted
    except Exception as e:
        try:
            import config
            config.log(f"[RedisIPC] sqlite deduct_largest error: {e}", 'error')
        except Exception:
            pass
        return 0

def deduct_amount_from_largest(amount: float, matchname: str = None):
    """
    Déduit `amount` des pertes stockées dans SQLite, en commençant par la plus grande.

    Args:
        matchname (str): si fourni, restreint la déduction aux script_types associés
            à ce match (évite de rattraper la perte d'un match différent tournant
            en parallèle dans un autre process). Si omis, comportement historique.

    Comportement identique à `bkp_deduct_amount_from_largest` mais opère sur la BDD
    de secours. Si Redis est disponible, les nouvelles valeurs sont également
    propagées via `bkp_set_loss`.
    Retourne la même structure : liste de tuples `(script_type, nouvelle_perte)`.
    """
    try:
        remaining = float(amount)
        if remaining <= 0:
            return False

        conn = _get_sqlite_conn()
        cur = conn.cursor()
        if matchname is not None:
            cur.execute(
                "SELECT script_type, loss FROM perte WHERE matchname = ? ORDER BY loss DESC",
                (str(matchname),),
            )
        else:
            cur.execute("SELECT script_type, loss FROM perte ORDER BY loss DESC")
        rows = cur.fetchall()
        if not rows:
            conn.close()
            return False

        modifications = []
        for script_type, val in rows:
            if remaining <= 0:
                break
            try:
                valf = float(val)
            except Exception:
                valf = 0.0
            if valf <= 0:
                continue
            if remaining >= valf:
                new_val = 0.0
                remaining -= valf
            else:
                new_val = round(valf - remaining, 8)
                remaining = 0.0

            cur.execute("UPDATE perte SET loss = ? WHERE script_type = ?", (float(new_val), script_type))
            modifications.append((script_type, float(new_val)))

        if modifications:
            conn.commit()
        conn.close()

        try:
            import config
            config.log(f"[RedisIPC] sqlite deduct_amount_from_largest modifications: {modifications}", 'debug')
        except Exception:
            pass
        return modifications
    except Exception as e:
        try:
            import config
            config.log(f"[RedisIPC] sqlite deduct_amount_from_largest error: {e}", 'error')
        except Exception:
            pass
        return False


def list_running(exclude_script_type: Optional[Iterable[str]] = None, matchname: str = "") -> bool:
    """
    Vérifie s'il existe au moins un script marqué comme running (1).

    `exclude_script_type` peut être une chaîne, un itérable de chaînes, ou None.
    Si fourni, on exclut ces scripts et on applique le filtre `matchname`
    (on ne compte que les enregistrements avec `matchname == ''` ou `matchname == matchname`).

    Returns:
        bool: True si au moins une entrée running est trouvée, False sinon.
    """
    import config
    exclude_script_type = ['15V1', '15V2']  # Forcer exclusion des scripts 15V1 et 15V2 pour éviter les conflits avec les scripts 15A
    excludes = set()
    if exclude_script_type is not None:
        # accepter une chaîne unique ou un itérable
        if isinstance(exclude_script_type, str):
            try:
                excludes.add(str(exclude_script_type).upper())
            except Exception:
                config.log(f"[RedisIPC] list_running invalid exclude_script_type: {exclude_script_type}", 'error')
        else:
            try:
                for s in exclude_script_type:
                    try:
                        excludes.add(str(s).upper())
                    except Exception:
                        continue
            except Exception:
                config.log(f"[RedisIPC] list_running invalid exclude_script_type iterable: {exclude_script_type}", 'error')

    # Fallback SQLite
    try:
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        if not excludes:
            cur.execute("SELECT 1 FROM running WHERE is_running = 1 LIMIT 1")
            row = cur.fetchone()
        else:
            placeholders = ','.join('?' for _ in excludes)
            sql = f"SELECT 1 FROM running WHERE is_running = 1 AND script_type NOT IN ({placeholders}) AND (matchname = '' OR matchname = ?) LIMIT 1"
            cur.execute(sql, tuple(excludes) + (matchname,))
            row = cur.fetchone()
        conn.close()
        found = bool(row)
        config.log(f"[RedisIPC] sqlite list_running exclude={sorted(list(excludes))} matchname='{matchname}' found: {found}", 'debug')
        return found
    except Exception:
        config.log(f"[RedisIPC] sqlite list_running error with exclude={sorted(list(excludes))} matchname='{matchname}'", 'error')
        return False


def any_other_match_active(exclude_script_types: Optional[Iterable[str]] = None) -> bool:
    """
    True s'il existe au moins un (script_type, matchname) marqué running=1 quelque
    part dans le système, scriptTypes de `exclude_script_types` exclus -- SANS
    filtre de matchname, contrairement à list_running() qui ne regarde qu'UN match
    précis. Demandé le 2026-11-11 : 15V1/15V2 ne doivent pas sortir complètement
    d'un match (et repartir chercher un nouveau match) tant qu'un AUTRE match
    tourne encore ailleurs dans le système, même sans perte active dessus --
    list_running(matchname=...) ne voyait que le match courant, laissant 15V1/15V2
    partir alors que 1530A/456P travaillaient encore sur un match complètement
    différent.
    """
    try:
        excludes = {str(s).upper() for s in exclude_script_types} if exclude_script_types else set()
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        if excludes:
            placeholders = ','.join('?' for _ in excludes)
            cur.execute(
                f"SELECT 1 FROM running WHERE is_running = 1 AND script_type NOT IN ({placeholders}) LIMIT 1",
                tuple(excludes),
            )
        else:
            cur.execute("SELECT 1 FROM running WHERE is_running = 1 LIMIT 1")
        row = cur.fetchone()
        conn.close()
        return bool(row)
    except Exception:
        return False


def get_other_active_matchnames(exclude_script_types: Optional[Iterable[str]] = None,
                                 exclude_matchname: Optional[str] = None) -> list:
    """
    Liste les matchnames distincts avec au moins un (script_type, matchname)
    running=1, scriptTypes de `exclude_script_types` exclus et `exclude_matchname`
    (le match courant) écarté. Sœur de any_other_match_active() : utilisée quand
    on a besoin de savoir LESQUELS plutôt que juste s'il y en a (demandé le
    2026-11-11 -- 15V1/15V2 doivent vérifier s'ils sont éligibles sur l'un de ces
    autres matchs avant de décider d'attendre ou de partir le rejoindre).
    """
    try:
        excludes = {str(s).upper() for s in exclude_script_types} if exclude_script_types else set()
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        clauses = ["is_running = 1", "matchname != ''"]
        params = []
        if excludes:
            placeholders = ','.join('?' for _ in excludes)
            clauses.append(f"script_type NOT IN ({placeholders})")
            params.extend(excludes)
        if exclude_matchname:
            clauses.append("matchname != ?")
            params.append(str(exclude_matchname))
        sql = f"SELECT DISTINCT matchname FROM running WHERE {' AND '.join(clauses)}"
        cur.execute(sql, tuple(params))
        rows = [r[0] for r in cur.fetchall()]
        conn.close()
        return rows
    except Exception:
        return []


def count_running(exclude_script_type: Optional[str] = None) -> int:
    """
    Retourne le nombre de scripts en cours, optionnellement en excluant un script donné.
    """
    try:
        exclude_upper = None
        if exclude_script_type is not None:
            try:
                exclude_upper = str(exclude_script_type).upper()
            except Exception:
                exclude_upper = None

        conn = _get_sqlite_conn()
        cur = conn.cursor()
        if exclude_upper is None:
            cur.execute("SELECT COUNT(*) FROM running WHERE is_running = 1")
            row = cur.fetchone()
        else:
            cur.execute("SELECT COUNT(*) FROM running WHERE is_running = 1 AND script_type != ?", (exclude_upper,))
            row = cur.fetchone()
        conn.close()
        return int(row[0]) if row and row[0] is not None else 0
    except Exception:
        return 0


def set_running(script_type: str, running: bool, matchname: str = "") -> bool:
    """
    Définit l'état d'exécution pour `script_type`.

    - Écrit dans Redis sur la clé `RUN_<SCRIPT>` si disponible (valeur '1' ou '0').
    - Écrit également dans la BDD SQLite de secours pour assurer la persistance.

    Args:
        script_type (str): identifiant du script
        running (bool): True si le script tourne, False sinon

    Returns:
        bool: True si opération réussie
    """
    try:
        st = str(script_type).upper()
        val = 1 if running else 0
        import config


        # Toujours écrire dans SQLite de secours
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        cur.execute("REPLACE INTO running (script_type, is_running, matchname) VALUES (?, ?, ?)", (st, int(val), str(matchname)))
        conn.commit()
        conn.close()

        try:
            config.log(f"[RedisIPC] set_running {st}={val}", 'debug')
        except Exception:
            config.log(f"[RedisIPC] set_running {st}={val}", 'debug')
            pass
        return True
    except Exception:
        config.log(f"[RedisIPC] set_running error for {script_type} with running={running} matchname='{matchname}'", 'error')
        return False


def get_interrupted_match(script_types: Iterable[str]) -> Optional[tuple]:
    """
    Match resté "en cours" (is_running=1) pour l'un des scriptTypes donnés — typiquement
    après un crash/kill du bot en plein match, la fin normale remettant tout à 0.
    Retourne (matchname, [scriptTypes encore en cours sur ce match]) ou None.
    """
    wanted = {str(st).upper() for st in script_types}
    try:
        conn = _get_sqlite_conn()
        rows = conn.execute(
            "SELECT script_type, matchname FROM running WHERE is_running = 1 AND matchname != ''"
        ).fetchall()
        conn.close()
    except Exception:
        return None
    by_match = {}
    for st, matchname in rows:
        if st in wanted:
            by_match.setdefault(matchname, []).append(st)
    if not by_match:
        return None
    matchname, sts = next(iter(by_match.items()))
    return matchname, sts


def get_running(script_type: str, default: int = 0) -> int:
    """
    Récupère l'état d'exécution pour `script_type`.

    Priorité à Redis si disponible, sinon lecture depuis SQLite.
    Retourne 1 si running, 0 sinon.
    """
    st = str(script_type).upper()
    # Vérifier Redis
    try:
        client = get_redis_client()
        if client is not None:
            val = client.get(f"RUN_{st}")
            if val is not None:
                try:
                    return int(val)
                except Exception:
                    return int(default)
    except Exception:
        pass

    # Fallback SQLite
    try:
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        cur.execute("SELECT is_running FROM running WHERE script_type = ?", (st,))
        row = cur.fetchone()
        conn.close()
        if not row:
            return int(default)
        return int(row[0])
    except Exception:
        return int(default)


def any_other_running(exclude_script_types: Optional[Iterable[str]] = None) -> bool:
    """
    Retourne True s'il existe au moins un autre script marqué comme "running"
    (valeur 1) dans Redis ou dans la BDD SQLite de secours, en excluant un
    ou plusieurs `exclude_script_types`.

    Args:
        exclude_script_types (Optional[Iterable[str]]): script(s) à exclure de la vérification

    Returns:
        bool: True s'il existe un autre script en cours, False sinon
    """
    excludes = set()
    if exclude_script_types is not None:
        # accepter une chaîne unique ou un itérable
        if isinstance(exclude_script_types, str):
            excludes.add(exclude_script_types.upper())
        else:
            for s in exclude_script_types:
                try:
                    excludes.add(str(s).upper())
                except Exception:
                    continue

    # Vérifier Redis en priorité
    try:
        client = get_redis_client()
        if client is not None:
            keys = client.keys('RUN_*')
            if keys:
                for k in keys:
                    try:
                        st = k.replace('RUN_', '', 1)
                        if st in excludes:
                            continue
                        v = client.get(k)
                        if v is None:
                            continue
                        if int(v) == 1:
                            return True
                    except Exception:
                        continue
            return False
    except Exception:
        pass

    # Fallback SQLite
    try:
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        if excludes:
            # construire clause dynamique
            placeholders = ','.join('?' for _ in excludes)
            sql = f"SELECT 1 FROM running WHERE is_running = 1 AND script_type NOT IN ({placeholders}) LIMIT 1"
            cur.execute(sql, tuple(excludes))
        else:
            cur.execute("SELECT 1 FROM running WHERE is_running = 1 LIMIT 1")
        row = cur.fetchone()
        conn.close()
        return bool(row)
    except Exception:
        return False
def add_gain_to_all(gain_value: float, matchname: str = 'GLOBAL') -> bool:
    """
    Ajoute `gain_value` au gain cumulé pour le match donné (un seul enregistrement par match).

    Args:
        gain_value (float): montant du gain à ajouter
        matchname (str): identifiant du match (ex: config.newmatch). Défaut 'GLOBAL'.

    Returns:
        bool: True si succès
    """
    try:
        gv = float(gain_value)
        key = str(matchname) if matchname else 'GLOBAL'
        conn = _get_sqlite_conn()
        conn.execute(
            "INSERT INTO gain (script_type, gain) VALUES (?, ?)"
            " ON CONFLICT(script_type) DO UPDATE SET gain = gain + excluded.gain",
            (key, gv),
        )
        conn.commit()
        conn.close()
        try:
            import config
            config.log(f"[RedisIPC] add_gain_to_all {key} += {gv}", 'debug')
        except Exception:
            pass
        return True
    except Exception as e:
        try:
            import config
            config.log(f"[RedisIPC] add_gain_to_all error for {matchname}: {e}", 'error')
        except Exception:
            pass
        return False


def get_total_loss(matchname: str = None, default: float = 0.0, exclude_script_types=None, only_active=False) -> float:
    """
    Retourne la somme des pertes cumulées de tous les script types confondus.

    Args:
        matchname (str): si fourni, restreint la somme aux pertes enregistrées pour
            ce match uniquement (évite de comparer un gain par match à une perte
            globale tous matchs confondus lorsque plusieurs matchs tournent en
            parallèle). Si omis, comportement historique : somme de tout -- utilisé
            volontairement SANS matchname (tous matchs confondus) pour le check de
            sortie 15V1/15V2 : une perte active sur un AUTRE match doit aussi les
            empêcher de sortir, pas seulement une perte sur le match courant
            (corrigé le 2026-11-09 : 15V1 avait quitté duckworth-cameron-norrie
            alors qu'une perte de 3.78€ (150) puis 1.92€ (300) était encore active
            sur rolland-de-ravel, un match totalement différent géré en parallèle
            par 1530A -- la perte scopée au seul match courant laissait passer ce
            cas, alors que deduct_largest() emprunte déjà sans distinction de
            match).
        exclude_script_types (Iterable[str]): script_types à exclure de la somme --
            utilisé pour les checks "sortie complète du match bloquée tant que perte
            en cours" (ex: Functions_431a.py/Functions_456P.py), avec ('15V1', '15V2')
            pour les mêmes raisons que deduct_largest les exclut déjà des scriptTypes
            empruntables : leur perte n'est récupérable par personne d'autre qu'eux-
            mêmes, donc 1530A/456P ne doit jamais attendre qu'elle se résolve (sinon
            blocage permanent si ces process sont arrêtés -- constaté le 2026-11-08).
            Si omis, comportement historique : aucune exclusion.
        only_active (bool) : ne compte que la perte des (script_type, matchname)
            encore marqués running=1 (table running) -- une perte dont le process
            propriétaire est reparti sur un autre match (ou s'est arrêté) est
            abandonnée, personne ne viendra jamais la recouvrir : elle ne doit pas
            bloquer indéfiniment la sortie d'un autre scriptType qui attendrait sa
            résolution (constaté le 2026-11-08 sur 015/ferrari-michele-mecarelli,
            1530A reparti sur un autre match avec cette perte encore ouverte,
            bloquant 15V1 pour toujours). Fonctionne avec OU sans `matchname` --
            sans `matchname`, le filtre running porte sur le couple
            (script_type, matchname) de chaque ligne de perte, pas sur un seul
            match (cf. `matchname=None` ci-dessous pour le cas d'usage).

    Returns:
        float: total des pertes, ou `default` si la table est vide ou en cas d'erreur
    """
    try:
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        exclude_script_types = [str(st).upper() for st in exclude_script_types] if exclude_script_types else []
        if matchname is not None:
            exclude_clause = ''
            params = [str(matchname)]
            if exclude_script_types:
                placeholders = ','.join('?' for _ in exclude_script_types)
                exclude_clause = f" AND perte.script_type NOT IN ({placeholders})"
                params.extend(exclude_script_types)
            if only_active:
                cur.execute(
                    "SELECT SUM(perte.loss) FROM perte "
                    "JOIN running ON running.script_type = perte.script_type AND running.matchname = perte.matchname "
                    f"WHERE perte.matchname = ? AND running.is_running = 1{exclude_clause}",
                    tuple(params),
                )
            else:
                cur.execute(f"SELECT SUM(perte.loss) FROM perte WHERE perte.matchname = ?{exclude_clause}", tuple(params))
        else:
            exclude_clause = ''
            params = []
            if exclude_script_types:
                placeholders = ','.join('?' for _ in exclude_script_types)
                exclude_clause = f" AND perte.script_type NOT IN ({placeholders})"
                params = list(exclude_script_types)
            if only_active:
                cur.execute(
                    "SELECT SUM(perte.loss) FROM perte "
                    "JOIN running ON running.script_type = perte.script_type AND running.matchname = perte.matchname "
                    f"WHERE running.is_running = 1{exclude_clause}",
                    tuple(params),
                )
            else:
                cur.execute(f"SELECT SUM(loss) FROM perte WHERE 1=1{exclude_clause}", tuple(params))
        row = cur.fetchone()
        conn.close()
        if not row or row[0] is None:
            return float(default)
        return float(row[0])
    except Exception as e:
        try:
            import config
            config.log(f"[RedisIPC] sqlite get_total_loss error: {e}", 'error')
        except Exception:
            pass
        return float(default)


def get_gain(script_type: str, default: float = 0.0) -> float:
    """
    Lit le gain cumulé pour `script_type` depuis SQLite.

    Args:
        script_type (str): identifiant du script
        default (float): valeur retournée si aucune entrée n'existe

    Returns:
        float: gain cumulé, ou `default`
    """
    try:
        st = str(script_type).upper()
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        cur.execute("SELECT gain FROM gain WHERE script_type = ?", (st,))
        row = cur.fetchone()
        conn.close()
        return float(row[0]) if row else float(default)
    except Exception:
        return float(default)


def get_total_gain(matchname: str = 'GLOBAL', default: float = 0.0) -> float:
    """
    Retourne le gain cumulé pour le match donné.

    Args:
        matchname (str): identifiant du match (ex: config.newmatch). Défaut 'GLOBAL'.
        default (float): valeur retournée si absent ou erreur

    Returns:
        float: gain cumulé du match, ou `default`
    """
    try:
        key = str(matchname) if matchname else 'GLOBAL'
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        cur.execute("SELECT gain FROM gain WHERE script_type = ?", (key,))
        row = cur.fetchone()
        conn.close()
        if not row or row[0] is None:
            return float(default)
        return float(row[0])
    except Exception:
        return float(default)


def reset_gain(script_type: str) -> bool:
    """
    Remet à zéro le gain cumulé pour `script_type` dans SQLite.

    Args:
        script_type (str): identifiant du script

    Returns:
        bool: True si succès
    """
    try:
        st = str(script_type).upper()
        conn = _get_sqlite_conn()
        cur = conn.cursor()
        cur.execute("REPLACE INTO gain (script_type, gain) VALUES (?, 0.0)", (st,))
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def bkp_deduct_amount_from_largest(amount: float):
    """
    Déduit un montant donné des clés PERTE_<SCRIPT> en commençant par la perte la plus élevée.

    Comportement:
    - Récupère toutes les clés `PERTE_*` et trie par valeur décroissante.
    - Déduit l'`amount` de la plus grande perte; si `amount` > valeur, met la perte à 0
      et continue sur la suivante avec le reliquat.
    - Écrit les nouvelles valeurs dans Redis via pipeline.

    Args:
        amount (float): montant à déduire (positif)

    Returns:
        list of tuple: liste d'éléments (script_type, nouvelle_perte) pour chaque clé modifiée,
                       dans l'ordre d'application.
    """
    client = get_redis_client()
    if client is None:
        return []
    
    import config
    try:
        keys = client.keys('PERTE_*')
        if not keys:
            return []
        # Obtenir toutes les valeurs
        vals = client.mget(keys)
        # Construire liste (key, float_val)
        pairs = []
        for k, v in zip(keys, vals):
            try:
                fv = float(v) if v is not None else 0.0
            except Exception:
                fv = 0.0
            pairs.append((k, fv))

        # Trier par valeur décroissante
        pairs.sort(key=lambda x: x[1], reverse=True)

        remaining = float(amount)
        modifications = []
        pipe = client.pipeline()
        for key, val in pairs:
            if remaining <= 0:
                break
            if val <= 0:
                continue
            if remaining >= val:
                # Consommer toute cette perte
                new_val = 0.0
                remaining -= val
            else:
                new_val = round(val - remaining, 8)
                remaining = 0.0

            pipe.set(key, new_val)
            # extraire script type du key PERTE_<SCRIPT>
            script_type = key.replace('PERTE_', '', 1)
            modifications.append((script_type, float(new_val)))

        if modifications:
            pipe.execute()
        config.log(f"[RedisIPC] deduct_amount_from_largest modifications: {modifications}", 'debug')
        return modifications
    except Exception:
        return []
