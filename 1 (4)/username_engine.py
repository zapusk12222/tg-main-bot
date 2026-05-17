import asyncio
import random
import re
import string
from typing import Optional

import aiohttp

USERNAME_LENGTHS = [5, 6, 7, 8, 9, 10]
USERNAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{4,31}$")

VOWELS = "aeiou"
CONSONANTS = "bcdfghjklmnpqrstvwxyz"
SOFT_SYLLABLES = (
    "al", "an", "ar", "av", "ay", "bel", "bio", "cy", "da", "del", "dia", "el", "en",
    "exo", "fy", "io", "ka", "ki", "ko", "la", "li", "lo", "lux", "ly", "ma", "mi",
    "mo", "neo", "nex", "no", "nova", "ny", "ora", "ox", "ra", "ri", "ro", "sa",
    "si", "sol", "ta", "ti", "tor", "va", "ve", "vi", "vox", "vy", "za", "zen", "zo"
)
PREFIXES = (
    "neo", "nex", "zen", "lux", "sol", "sky", "ray", "vex", "vox", "nova", "luna",
    "aero", "byte", "dash", "echo", "flux", "glow", "hyper", "mono", "orbit", "pixel",
    "prime", "storm", "terra", "ultra", "vibe"
)
SUFFIXES = (
    "io", "ix", "ly", "fy", "go", "up", "x", "q", "hq", "lab", "hub", "now", "pro",
    "max", "one", "way", "box", "bit", "fox", "cat", "dev", "top", "app"
)
TRENDY_STEMS = (
    "neo", "nex", "zen", "lux", "sol", "sky", "ray", "vox", "vex", "nova", "luna",
    "mira", "kira", "zora", "lyra", "velo", "aero", "echo", "flux", "glow", "mono",
    "orbit", "pixel", "terra", "ultra", "vibe", "byte", "dash", "prime"
)
RARE_TAILS = ("x", "z", "q", "io", "ix", "ly", "fy", "go", "hq", "up", "dev", "lab", "hub")


def _fit_username(value: str, length: int) -> Optional[str]:
    value = re.sub(r"[^a-zA-Z0-9_]", "", value.lower())
    if len(value) > length:
        value = value[:length]
    if len(value) < length:
        alphabet = string.ascii_lowercase + string.digits
        value += "".join(random.choice(alphabet) for _ in range(length - len(value)))
    value = value.strip("_")
    if not value:
        return None
    if not value[0].isalpha():
        value = random.choice(string.ascii_lowercase) + value[1:]
    if value[-1] == "_":
        value = value[:-1] + random.choice(string.ascii_lowercase + string.digits)
    if USERNAME_RE.match(value):
        return value
    return None


def random_username(length: int) -> str:
    first = random.choice(string.ascii_lowercase)
    middle_alphabet = string.ascii_lowercase + string.digits + "_"
    last_alphabet = string.ascii_lowercase + string.digits
    middle = "".join(random.choice(middle_alphabet) for _ in range(max(0, length - 2)))
    last = random.choice(last_alphabet)
    return first + middle + last


def _syllable_username(length: int) -> str:
    value = ""
    while len(value) < length:
        value += random.choice(SOFT_SYLLABLES)
    return _fit_username(value, length) or random_username(length)


def _brand_username(length: int) -> str:
    variants = [
        random.choice(PREFIXES) + random.choice(SUFFIXES),
        random.choice(PREFIXES) + random.choice(SOFT_SYLLABLES),
        random.choice(SOFT_SYLLABLES) + random.choice(SUFFIXES),
    ]
    random.shuffle(variants)
    for value in variants:
        fitted = _fit_username(value, length)
        if fitted:
            return fitted
    return _syllable_username(length)


def _cv_username(length: int) -> str:
    value = []
    start_with_consonant = random.random() < 0.8
    for i in range(length):
        use_consonant = (i % 2 == 0) if start_with_consonant else (i % 2 == 1)
        value.append(random.choice(CONSONANTS if use_consonant else VOWELS))
    return _fit_username("".join(value), length) or random_username(length)


def _digit_tail_username(length: int) -> str:
    for _ in range(40):
        stem = random.choice(TRENDY_STEMS + SOFT_SYLLABLES)
        stem = re.sub(r"[^a-z]", "", stem.lower())
        if not stem:
            continue
        min_stem_len = 2 if length <= 5 else 3
        max_stem_len = max(min_stem_len, length - 1)
        stem = stem[:random.randint(min(len(stem), min_stem_len), min(len(stem), max_stem_len))]
        tail_len = length - len(stem)
        if tail_len <= 0:
            continue
        if tail_len == 1:
            tail = random.choice(string.digits + "xzqy")
        elif tail_len == 2:
            tail = random.choice([
                random.choice(string.digits) + random.choice(string.digits),
                random.choice(string.digits) + random.choice("xzqy"),
                random.choice("xzqy") + random.choice(string.digits),
                random.choice(RARE_TAILS)[:2],
            ])
        else:
            tail = (random.choice(RARE_TAILS) + "".join(random.choice(string.digits) for _ in range(tail_len)))[:tail_len]
        fitted = _fit_username(stem + tail, length)
        if fitted:
            return fitted
    return random_username(length)


def _underscore_username(length: int) -> str:
    if length < 5:
        return random_username(length)
    for _ in range(30):
        left_len = random.randint(2, max(2, length - 3))
        right_len = length - left_len - 1
        if right_len < 1:
            continue
        left = re.sub(r"[^a-z]", "", random.choice(TRENDY_STEMS + SOFT_SYLLABLES).lower())[:left_len]
        if len(left) < left_len:
            left = (left + _cv_username(left_len))[:left_len]
        if right_len == 1:
            right = random.choice(string.digits + "xzqy")
        else:
            right = (random.choice(RARE_TAILS) + "".join(random.choice(string.digits) for _ in range(right_len)))[:right_len]
        fitted = _fit_username(f"{left}_{right}", length)
        if fitted:
            return fitted
    return _digit_tail_username(length)


def beautiful_username(length: int) -> str:
    if length <= 6:
        generators = (_digit_tail_username, _underscore_username, _cv_username, _brand_username, _syllable_username, random_username)
        weights = (0.42, 0.22, 0.16, 0.10, 0.06, 0.04)
    else:
        generators = (_brand_username, _syllable_username, _digit_tail_username, _cv_username, _underscore_username, random_username)
        weights = (0.28, 0.24, 0.22, 0.14, 0.08, 0.04)
    return random.choices(generators, weights=weights, k=1)[0](length)


async def check_username_available(username: str, session: aiohttp.ClientSession) -> Optional[bool]:
    if not USERNAME_RE.match(username):
        return None
    url = f"https://t.me/{username}"
    try:
        async with session.get(url, allow_redirects=True) as resp:
            if resp.status in {404, 410}:
                return True
            if resp.status in {401, 403, 429, 500, 502, 503, 504}:
                return None
            raw = await resp.content.read(64 * 1024)
            lower = raw.decode("utf-8", errors="ignore").lower()
            if "username not found" in lower or "tgme_username_link" in lower:
                return True
            if "tgme_page_title" in lower or "tgme_page_extra" in lower or "tgme_page_description" in lower:
                return False
            if "tgme_page" not in lower:
                return True
            return None
    except Exception:
        return None


async def find_available_usernames(
    length: int,
    amount: int = 30,
    max_attempts: int = 12000,
    concurrency: int = 80,
    request_timeout: float = 3.5,
    batch_pause: float = 0.0,
) -> list[str]:
    found: list[str] = []
    checked: set[str] = set()
    attempts = 0
    timeout = aiohttp.ClientTimeout(total=request_timeout)
    connector = aiohttp.TCPConnector(limit=concurrency, ttl_dns_cache=300)
    headers = {"User-Agent": "Mozilla/5.0"}

    async with aiohttp.ClientSession(headers=headers, timeout=timeout, connector=connector) as session:
        while len(found) < amount and attempts < max_attempts:
            candidates: list[str] = []
            while len(candidates) < concurrency and attempts < max_attempts:
                username = beautiful_username(length)
                if username in checked:
                    continue
                checked.add(username)
                candidates.append(username)
                attempts += 1

            async def probe(candidate: str) -> tuple[str, Optional[bool]]:
                return candidate, await check_username_available(candidate, session)

            tasks = [asyncio.create_task(probe(candidate)) for candidate in candidates]
            try:
                for task in asyncio.as_completed(tasks):
                    username, available = await task
                    if available is True:
                        found.append(username)
                        if len(found) >= amount:
                            break
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

            if batch_pause:
                await asyncio.sleep(batch_pause)
    return found[:amount]
