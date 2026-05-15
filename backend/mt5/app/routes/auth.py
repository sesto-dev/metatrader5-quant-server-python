import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps

import jwt
import redis
from flasgger import swag_from
from flask import Blueprint, current_app, jsonify, request

import MetaTrader5 as mt5

logger = logging.getLogger(__name__)

auth_bp = Blueprint('auth', __name__)

SESSION_TIMEOUT = 30 * 60  # 30 minutos
SESSION_KEY_PREFIX = "mt5:session:"
# The MT5 terminal can only host one logged-in account at a time. We track
# which login currently "owns" the terminal so a second user can't silently
# hijack the active account.
CURRENT_LOGIN_KEY = "mt5:current_login"

_redis_client = None


def init_session_store(redis_url):
    """Initialize the Redis-backed session store. Must be called at app startup."""
    global _redis_client
    client = redis.Redis.from_url(redis_url, decode_responses=True)
    client.ping()
    _redis_client = client
    logger.info("Connected to Redis session store at %s", redis_url)


def _r():
    if _redis_client is None:
        raise RuntimeError("Session store not initialized; call init_session_store() at startup")
    return _redis_client


def _session_key(session_id):
    return f"{SESSION_KEY_PREFIX}{session_id}"


def _save_session(session_id, data):
    _r().setex(_session_key(session_id), SESSION_TIMEOUT, json.dumps(data, default=str))


def _load_session(session_id):
    raw = _r().get(_session_key(session_id))
    return json.loads(raw) if raw else None


def _delete_session(session_id):
    _r().delete(_session_key(session_id))


def _touch_session(session_id):
    _r().expire(_session_key(session_id), SESSION_TIMEOUT)


def require_auth(f):
    """Middleware de autenticación"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        token = None

        if 'Authorization' in request.headers:
            try:
                token = request.headers['Authorization'].split(" ")[1]
            except IndexError:
                return jsonify({'error': 'Token malformado'}), 401

        if not token:
            return jsonify({'error': 'Token requerido'}), 401

        try:
            data = jwt.decode(token, current_app.config['SECRET_KEY'], algorithms=["HS256"])
            session_id = data['session_id']

            if _load_session(session_id) is None:
                return jsonify({'error': 'Sesión expirada'}), 401

            _touch_session(session_id)
        except jwt.ExpiredSignatureError:
            return jsonify({'error': 'Token expirado'}), 401
        except jwt.InvalidTokenError:
            return jsonify({'error': 'Token inválido'}), 401

        return f(*args, **kwargs)

    return decorated_function


@auth_bp.route('/login', methods=['POST'])
@swag_from({
    'tags': ['Authentication'],
    'parameters': [
        {
            'name': 'credentials',
            'in': 'body',
            'required': True,
            'schema': {
                'type': 'object',
                'properties': {
                    'login': {'type': 'integer', 'description': 'Login MT5'},
                    'password': {'type': 'string', 'description': 'Password MT5'},
                    'server': {'type': 'string', 'description': 'Servidor MT5'},
                    'force': {
                        'type': 'boolean',
                        'description': 'Reemplazar la cuenta activa si pertenece a otro login',
                        'default': False,
                    },
                },
                'required': ['login', 'password', 'server']
            }
        }
    ],
    'responses': {
        200: {
            'description': 'Login exitoso',
            'schema': {
                'type': 'object',
                'properties': {
                    'token': {'type': 'string'},
                    'expires_in': {'type': 'integer'},
                    'account_info': {'type': 'object'}
                }
            }
        },
        401: {'description': 'Credenciales inválidas'},
        409: {'description': 'Otra cuenta MT5 activa; usar force=true para reemplazar'},
        500: {'description': 'Error interno del servidor'}
    }
})
def login():
    """
    Autenticación en MetaTrader 5
    ---
    description: Inicia sesión en MT5 y devuelve un token de acceso.
    """
    try:
        data = request.get_json()

        if not data or not all(k in data for k in ['login', 'password', 'server']):
            return jsonify({'error': 'Login, password y server son requeridos'}), 400

        login_id = int(data['login'])
        force = bool(data.get('force', False))

        # The MT5 terminal serves a single account at a time. Refuse to swap
        # the active account silently — the caller must opt in with force=true.
        current_login_raw = _r().get(CURRENT_LOGIN_KEY)
        if current_login_raw is not None and int(current_login_raw) != login_id and not force:
            return jsonify({
                'error': (
                    f'Another MT5 account ({current_login_raw}) is currently active on this terminal. '
                    'Wait for the session to expire, log out, or retry with force=true.'
                )
            }), 409

        authorized = mt5.login(
            login=login_id,
            password=str(data['password']),
            server=str(data['server'])
        )

        if not authorized:
            error_code = mt5.last_error()
            logger.error(f"Error de login MT5: {error_code}")
            return jsonify({'error': 'Credenciales inválidas o error de conexión'}), 401

        account_info = mt5.account_info()
        if account_info is None:
            return jsonify({'error': 'Error obteniendo información de cuenta'}), 500

        session_id = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=SESSION_TIMEOUT)

        _save_session(session_id, {
            'login': login_id,
            'server': data['server'],
            'created_at': now.isoformat(),
            'expires_at': expires_at.isoformat(),
            'account_info': account_info._asdict(),
        })
        _r().setex(CURRENT_LOGIN_KEY, SESSION_TIMEOUT, login_id)

        token = jwt.encode(
            {'session_id': session_id, 'login': login_id, 'exp': expires_at},
            current_app.config['SECRET_KEY'],
            algorithm="HS256",
        )

        return jsonify({
            'token': token,
            'expires_in': SESSION_TIMEOUT,
            'account_info': account_info._asdict()
        })

    except Exception as e:
        logger.error(f"Error en login: {str(e)}")
        return jsonify({'error': 'Error interno del servidor'}), 500


@auth_bp.route('/logout', methods=['POST'])
@require_auth
@swag_from({
    'tags': ['Authentication'],
    'security': [{'ApiKeyAuth': []}],
    'responses': {
        200: {'description': 'Logout exitoso'},
        401: {'description': 'Token inválido'}
    }
})
def logout():
    """
    Cerrar Sesión
    ---
    description: Cierra la sesión actual. No desconecta el terminal MT5 — eso afectaría a otros usuarios concurrentes.
    """
    try:
        token = request.headers.get('Authorization').split(" ")[1]
        data = jwt.decode(token, current_app.config['SECRET_KEY'], algorithms=["HS256"])
        session_id = data['session_id']

        session = _load_session(session_id)
        _delete_session(session_id)

        # Only release the terminal "ownership" marker if this session owned it.
        # We deliberately do NOT call mt5.shutdown(): it disconnects the terminal
        # process and would break every other live session.
        if session is not None:
            current_login_raw = _r().get(CURRENT_LOGIN_KEY)
            if current_login_raw is not None and int(current_login_raw) == int(session['login']):
                _r().delete(CURRENT_LOGIN_KEY)

        return jsonify({'message': 'Logout exitoso'})

    except Exception as e:
        logger.error(f"Error en logout: {str(e)}")
        return jsonify({'error': 'Error interno del servidor'}), 500


@auth_bp.route('/session', methods=['GET'])
@require_auth
@swag_from({
    'tags': ['Authentication'],
    'security': [{'ApiKeyAuth': []}],
    'responses': {
        200: {
            'description': 'Información de sesión',
            'schema': {
                'type': 'object',
                'properties': {
                    'session_id': {'type': 'string'},
                    'login': {'type': 'integer'},
                    'server': {'type': 'string'},
                    'expires_at': {'type': 'string'},
                    'account_info': {'type': 'object'}
                }
            }
        },
        401: {'description': 'Token inválido'}
    }
})
def session_info():
    """
    Información de Sesión
    ---
    description: Obtiene información de la sesión actual.
    """
    try:
        token = request.headers.get('Authorization').split(" ")[1]
        data = jwt.decode(token, current_app.config['SECRET_KEY'], algorithms=["HS256"])
        session_id = data['session_id']

        session = _load_session(session_id)
        if session is None:
            return jsonify({'error': 'Sesión expirada'}), 401

        return jsonify({
            'session_id': session_id,
            'login': session['login'],
            'server': session['server'],
            'expires_at': session['expires_at'],
            'account_info': session['account_info']
        })

    except Exception as e:
        logger.error(f"Error obteniendo sesión: {str(e)}")
        return jsonify({'error': 'Error interno del servidor'}), 500
