"""Шифрование того, что покидает машину: сессии бирж и состояние бота в репозитории.

Только стандартная библиотека. Две схемы, одна и та же начинка — поток ключей из
HMAC-SHA256 (так же устроен HKDF-expand) и подпись HMAC по правилу «сначала шифруй,
потом подписывай»; для потока и подписы разные подключи.

Схема симметричная — seal/unseal: ключ из токена бота, годится там, где токен есть
(состояние бота в репозитории: шифрует и читает только сервер).

Схема асимметричная — seal_for/unseal_with (ECIES на Curve25519, RFC 7748): шифровать
может любой, у кого есть открытый ключ бота, а читает только владелец закрытого —
сам бот. Так файл сессии создаётся на компьютере пользователя без токена бота и
остаётся нечитаемым для всех, включая тех, через кого он едет.
"""

from __future__ import annotations

import hashlib
import hmac
import os

MAGIC = b"FLB1"  # симметричный файл
ECIES_MAGIC = b"FLB2"  # асимметричный файл
NONCE_SIZE = 16
TAG_SIZE = 32
BASE_POINT = (9).to_bytes(32, "little")
_P = 2**255 - 19


def _derive_keys(material: bytes, label: bytes) -> tuple[bytes, bytes]:
    """(ключ потока, ключ подписи) из любого ключевого материала."""
    root = hmac.new(material, b"flbot-seal-v1" + label, hashlib.sha256).digest()
    derive = lambda name: hmac.new(root, name, hashlib.sha256).digest()  # noqa: E731
    return derive(b"stream"), derive(b"tag")


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = [
        hmac.new(key, nonce + index.to_bytes(4, "big"), hashlib.sha256).digest()
        for index in range((length + 31) // 32)
    ]
    return b"".join(blocks)[:length]


def _xor(data: bytes, stream: bytes) -> bytes:
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream, "big")).to_bytes(len(data), "big")


def _encrypt(keys: tuple[bytes, bytes], data: bytes) -> bytes:
    """nonce + подпись + шифртекст; одинаковые данные каждый раз дают разные байты."""
    stream_key, tag_key = keys
    nonce = os.urandom(NONCE_SIZE)
    cipher = _xor(data, _keystream(stream_key, nonce, len(data)))
    tag = hmac.new(tag_key, nonce + cipher, hashlib.sha256).digest()
    return nonce + tag + cipher


def _decrypt(keys: tuple[bytes, bytes], nonce: bytes, tag: bytes, cipher: bytes) -> bytes | None:
    stream_key, tag_key = keys
    expected = hmac.new(tag_key, nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        return None
    return _xor(cipher, _keystream(stream_key, nonce, len(cipher)))


# --- симметричная схема: состояние бота ---


def seal(data: bytes, token: str) -> bytes:
    """Шифрует ключом из токена бота."""
    return MAGIC + _encrypt(_derive_keys(token.encode("utf-8"), b"state"), data)


def unseal(blob: bytes, token: str) -> bytes | None:
    """Расшифровывает. None — файл чужой, битый или сделан с другим токеном."""
    header = len(MAGIC) + NONCE_SIZE + TAG_SIZE
    if not token or not blob.startswith(MAGIC) or len(blob) < header:
        return None
    nonce = blob[len(MAGIC) : len(MAGIC) + NONCE_SIZE]
    tag = blob[len(MAGIC) + NONCE_SIZE : header]
    return _decrypt(_derive_keys(token.encode("utf-8"), b"state"), nonce, tag, blob[header:])


# --- асимметричная схема: файлы сессий ---


def x25519(scalar: bytes, point: bytes) -> bytes:
    """Умножение на Curve25519 по лестнице Монтгомери (RFC 7748, п. 5).

    Чистый Python, время выполнения зависит от данных. Здесь это допустимо: на
    компьютере пользователя шифруется одноразовым ключом файл, который и так лежит
    на этом же компьютере, а сервер расшифровывает на своей машине.
    """
    if len(scalar) != 32 or len(point) != 32:
        raise ValueError("нужны 32 байта скаляра и 32 байта точки")
    clamped = bytearray(scalar)
    clamped[0] &= 248
    clamped[31] &= 127
    clamped[31] |= 64
    bits = int.from_bytes(clamped, "little")
    x1 = int.from_bytes(point, "little") & ((1 << 255) - 1)
    x2, z2, x3, z3 = 1, 0, x1, 1
    swap = 0
    for shift in range(254, -1, -1):
        current = (bits >> shift) & 1
        swap ^= current
        if swap:
            x2, x3, z2, z3 = x3, x2, z3, z2
        swap = current
        a = (x2 + z2) % _P
        aa = a * a % _P
        b = (x2 - z2) % _P
        bb = b * b % _P
        e = (aa - bb) % _P
        c = (x3 + z3) % _P
        d = (x3 - z3) % _P
        da = d * a % _P
        cb = c * b % _P
        x3 = (da + cb) % _P
        x3 = x3 * x3 % _P
        z3 = (da - cb) % _P
        z3 = z3 * z3 % _P
        z3 = z3 * x1 % _P
        x2 = aa * bb % _P
        z2 = e * (aa + 121665 * e) % _P
    if swap:
        x2, x3, z2, z3 = x3, x2, z3, z2
    return (x2 * pow(z2, _P - 2, _P) % _P).to_bytes(32, "little")


def session_keys(token: str) -> tuple[bytes, bytes]:
    """Пара ключей бота для файлов сессий: (закрытый скаляр, открытая точка).

    Обе выводятся из токена бота: смена токена означает, что старые файлы сессий
    больше не читаются, а открытую точку надо обновить в session_store.PUBLIC_KEY.
    """
    private = hashlib.sha256(b"flbot-session-key-v1" + token.encode("utf-8")).digest()
    return private, x25519(private, BASE_POINT)


def seal_for(data: bytes, public_point: bytes) -> bytes:
    """Шифрует для владельца закрытого ключа; одноразовый ключ свой у каждого файла."""
    ephemeral = os.urandom(32)
    shared = x25519(ephemeral, public_point)
    sealed = _encrypt(_derive_keys(shared, b"session"), data)
    return ECIES_MAGIC + x25519(ephemeral, BASE_POINT) + sealed


def unseal_with(blob: bytes, private_scalar: bytes) -> bytes | None:
    """Расшифровывает закрытым ключом. None — файл чужой, битый или для другого ключа."""
    header = len(ECIES_MAGIC) + 32 + NONCE_SIZE + TAG_SIZE
    if not blob.startswith(ECIES_MAGIC) or len(blob) < header:
        return None
    start = len(ECIES_MAGIC)
    shared = x25519(private_scalar, blob[start : start + 32])
    if shared == bytes(32):  # точка малого порядка: общего секрета нет
        return None
    nonce = blob[start + 32 : start + 32 + NONCE_SIZE]
    tag = blob[start + 32 + NONCE_SIZE : header]
    return _decrypt(_derive_keys(shared, b"session"), nonce, tag, blob[header:])
