"""Пароль сайта: только стандартная библиотека Python, чтобы скрипт развёртывания мог запустить
этот файл где угодно (Mac, Cloud Shell) без установки FastAPI:

    python3 kartirovanie/web/passwords.py        — спросит пароль (не виден на экране), напечатает отпечаток

На сервере хранится только отпечаток (scrypt с солью), сам пароль — нигде.
"""
import base64
import getpass
import hashlib
import hmac
import secrets
import sys


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    b = lambda x: base64.b64encode(x).decode()
    return f"scrypt$16384$8$1${b(salt)}${b(dk)}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, dk = stored.split("$")
        if kind != "scrypt":
            return False
        want = base64.b64decode(dk)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt),
                             n=int(n), r=int(r), p=int(p), dklen=len(want))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, want)


def fingerprint(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode()).hexdigest()[:16]


def main():
    while True:
        p1 = getpass.getpass("Новый пароль для сайта (не меньше 10 знаков): ")
        if len(p1) < 10:
            print("Слишком короткий.", file=sys.stderr)
            continue
        if getpass.getpass("Ещё раз: ") != p1:
            print("Не совпали, попробуйте снова.", file=sys.stderr)
            continue
        break
    print(hash_password(p1))


if __name__ == "__main__":
    main()
