"""模組包的簽章與金鑰（D205）：後量子的 ML-DSA-65 加上傳統的 Ed25519，兩個都對才算對。

照 RFC 10073 的組合簽章 id-MLDSA65-Ed25519-SHA512 做，不自己發明；tests/test_module_package.py 用它附的測試資料核對。
數學都在 cryptography 這個套件（48 版起有 ML-DSA）裡，這裡只照規定把兩個簽章接在一起。
沒有套件時一律說「沒辦法檢查」，不會跳過檢查。"""

import base64
import hashlib
import json
import os

ALGORITHM = "id-MLDSA65-Ed25519-SHA512"
PREFIX, LABEL = b"CompositeAlgorithmSignatures2025", b"COMPSIG-MLDSA65-Ed25519-SHA512"
ML_PUBLIC, ML_SIGNATURE, SEED = 1952, 3309, 32  # 位元組數；Ed25519 的公鑰 32、簽章 64，接在後面
PUBLIC, SIGNATURE, SECRET = ML_PUBLIC + 32, ML_SIGNATURE + 64, SEED + 32
SCRYPT = {"n": 2 ** 16, "r": 8, "p": 1}  # 密碼變成金鑰：約 64 MB 記憶體，猜一次就要付一次這個代價
SHORTEST = 10


class SignError(Exception):
    """簽不了、驗不了，或驗出來不對。訊息就是要給人看的那一句。"""


class NoLibrary(SignError):
    """這台電腦還沒有 cryptography，或版本太舊。"""


def _library():
    """要用的時候才載入：沒裝的人，模組照樣打得開，頁面會請他按「安裝簽章套件」。"""
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa
    except ImportError:
        raise NoLibrary("這台電腦還沒有檢查簽章用的套件，所以現在不能裝模組包，也不能打包。"
                        "先連上網路，按「安裝簽章套件」；裝好之後不用網路也能用。") from None
    return ed25519, mldsa


def ready():
    try:
        _library()
    except NoLibrary:
        return False
    return True


def _message(data, context):
    if len(context) > 255:
        raise SignError("簽章的用途標記太長。")
    return PREFIX + LABEL + bytes([len(context)]) + context + hashlib.sha512(data).digest()


def new_secret():
    """全新的一把：兩個演算法各自的亂數接在一起，不跟別的地方共用。"""
    return os.urandom(SECRET)


def _keys(secret):
    ed25519, mldsa = _library()
    if len(secret) != SECRET:
        raise SignError("金鑰的長度不對。")
    return (mldsa.MLDSA65PrivateKey.from_seed_bytes(secret[:SEED]),
            ed25519.Ed25519PrivateKey.from_private_bytes(secret[SEED:]))


def public_of(secret):
    post, classic = _keys(secret)
    return post.public_key().public_bytes_raw() + classic.public_key().public_bytes_raw()


def sign(secret, data, context=b""):
    post, classic = _keys(secret)
    message = _message(data, context)
    return post.sign(message, LABEL) + classic.sign(message)


def verify(public, signature, data, context=b""):
    """兩個簽章都對才回 True；任何一個不對、長度不對、金鑰讀不懂都回 False。"""
    ed25519, mldsa = _library()
    from cryptography.exceptions import InvalidSignature
    if len(public) != PUBLIC or len(signature) != SIGNATURE:
        return False
    message = _message(data, context)
    try:
        mldsa.MLDSA65PublicKey.from_public_bytes(public[:ML_PUBLIC]).verify(signature[:ML_SIGNATURE], message, LABEL)
        ed25519.Ed25519PublicKey.from_public_bytes(public[ML_PUBLIC:]).verify(signature[ML_SIGNATURE:], message)
    except (InvalidSignature, ValueError):
        return False
    return True


def fingerprint(public):
    """公鑰的指紋：認作者用這個，不用名字（名字誰都能取）。"""
    return hashlib.sha256(public).hexdigest()


def short(mark):
    """給人比對的寫法：前 32 個字，四個一組（128 位元，做不出另一把一樣的）。"""
    return " ".join(mark[i:i + 4] for i in range(0, 32, 4))


# 存在電腦上的金鑰：用密碼鎖起來

def lock(secret, password):
    if len(password) < SHORTEST:
        raise SignError(f"密碼至少要 {SHORTEST} 個字。可以用幾個不相干的詞接起來，好記又難猜。")
    _library()
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, nonce = os.urandom(16), os.urandom(12)
    sealed = AESGCM(_stretch(password, salt)).encrypt(nonce, secret, LABEL)
    return {"salt": encode(salt), "nonce": encode(nonce), "sealed": encode(sealed)}


def unlock(box, password):
    _library()
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        salt, nonce, sealed = (decode(box[k]) for k in ("salt", "nonce", "sealed"))
        return AESGCM(_stretch(password, salt)).decrypt(nonce, sealed, LABEL)
    except InvalidTag:
        raise SignError("密碼不對，再試一次。") from None
    except (KeyError, TypeError, ValueError):
        raise SignError("存金鑰的檔案壞了。用復原金鑰換一把新的。") from None


def _stretch(password, salt):
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    return Scrypt(salt=salt, length=32, **SCRYPT).derive(password.encode("utf-8"))


# 復原金鑰：32 個位元組的亂數，寫成可以抄在紙上的字

def new_recovery():
    return os.urandom(SEED)


def recovery_secret(root):
    """紙上的 32 個位元組各推出兩個演算法的種子（HKDF，用途標記不同，互相推不回去）。"""
    _library()
    from cryptography.hazmat.primitives.hashes import SHA512
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return b"".join(HKDF(algorithm=SHA512(), length=SEED, salt=None, info=b"iplot-recovery-" + part).derive(root)
                    for part in (b"mldsa65", b"ed25519"))


def recovery_text(root):
    """56 個字：前 32 個位元組是金鑰，後 3 個是檢查碼，抄錯會被發現。"""
    text = base64.b32encode(root + hashlib.sha256(root).digest()[:3]).decode()
    return "-".join(text[i:i + 4] for i in range(0, len(text), 4))


def recovery_root(text):
    plain = "".join(c for c in text.upper() if c not in "- \t\r\n")
    try:
        raw = base64.b32decode(plain)
    except ValueError:
        raw = b""
    if len(raw) != SEED + 3 or hashlib.sha256(raw[:SEED]).digest()[:3] != raw[SEED:]:
        raise SignError("復原金鑰抄錯了。它有 56 個字，只有英文字母 A 到 Z 和數字 2 到 7，再對一次。")
    return raw[:SEED]


# 小工具：檔案裡的寫法固定，同樣的內容永遠是同樣的位元組

def encode(raw):
    return base64.b64encode(raw).decode("ascii")


def decode(text):
    if not isinstance(text, str):
        raise ValueError("不是文字")
    return base64.b64decode(text, validate=True)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def parse(raw):
    """讀 JSON；同一個鍵寫兩次就不收（兩個程式可能各讀到不同的那一個）。"""
    def once(pairs):
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError("同一個鍵寫了兩次")
        return dict(pairs)
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=once)
    except RecursionError:
        raise ValueError("包了太多層") from None
