import asyncio
from datetime import datetime, timezone
import hashlib
import html as html_lib
from io import BytesIO
import json
import os
import re
from pathlib import Path
from urllib.parse import unquote, urljoin
from PIL import Image, UnidentifiedImageError
from playwright.async_api import async_playwright

TARGET_URL = "https://www.facebook.com/AHEFDuyuru/photos"
OUTPUT_DIR = Path("photos")
MANIFEST_PATH = Path("photos/manifest.json")
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}

SCROLL_STEPS = 10
SCROLL_PAUSE_SEC = 2.0
MIN_DIMENSION = 500


def load_manifest() -> dict:
    if MANIFEST_PATH.exists():
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
        data.setdefault("hashes", [])
        data.setdefault("entries", [])
        return data
    return {"hashes": [], "entries": []}


def save_manifest(data: dict) -> None:
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def parse_cookie_header(cookie_str: str) -> list[dict]:
    cookies = []
    for part in cookie_str.split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name or not value:
            continue
        cookies.append(
            {
                "name": name,
                "value": value,
                "domain": ".facebook.com",
                "path": "/",
                "httpOnly": False,
                "secure": True,
                "sameSite": "None",
            }
        )
    return cookies


def normalize_url(raw_url: str) -> str:
    cleaned = html_lib.unescape(raw_url.strip())
    cleaned = cleaned.replace("\\/", "/").replace("\\u0026", "&")
    return unquote(cleaned)


def is_skippable_url(url: str) -> bool:
    low = url.lower()
    return any(
        token in low
        for token in [
            "emoji",
            "static.xx.fbcdn.net/rsrc.php",
            "t39.30808-1/",
            "s50x50",
            "s100x100",
            "p50x50",
            "p100x100",
        ]
    )


def extract_urls_from_html(raw_html: str) -> list[str]:
    cleaned = html_lib.unescape(raw_html).replace("\\/", "/").replace("\\u0026", "&")
    matches = re.findall(
        r'https?://[^\s"\'<>\\]+?\.(?:jpg|jpeg|png|webp)(?:\?[^\s"\'<>\\]*)?',
        cleaned,
        flags=re.IGNORECASE,
    )
    results = []
    seen = set()
    for raw in matches:
        url = normalize_url(raw)
        if not url.startswith("http") or is_skippable_url(url):
            continue
        if url not in seen:
            seen.add(url)
            results.append(url)
    return results


def detect_extension(content_type: str, url: str) -> str:
    ct = (content_type or "").lower()
    if "png" in ct:
        return ".png"
    if "webp" in ct:
        return ".webp"
    if "jpeg" in ct or "jpg" in ct:
        return ".jpg"
    match = re.search(r"\.(jpg|jpeg|png|webp)", url.lower())
    return f".{match.group(1)}" if match else ".jpg"


def get_valid_dimensions(content: bytes, min_dim: int = MIN_DIMENSION) -> tuple[int, int] | None:
    try:
        with Image.open(BytesIO(content)) as im:
            width, height = im.size
            if width < min_dim or height < min_dim:
                return None
            return int(width), int(height)
    except (UnidentifiedImageError, OSError):
        return None


async def detect_login_wall(page) -> tuple[bool, str]:
    """Sayfanin login ekranina / giris duvarina dusup dusmedigini kontrol eder."""
    current_url = page.url or ""
    if any(path in current_url.lower() for path in ["/login", "checkpoint", "recover"]):
        return True, f"Login URL yonlendirmesi algilandi ({current_url})"

    signals = await page.evaluate(
        """() => {
            const hasPassInput = Boolean(document.querySelector('input[type="password"]'));
            const hasLoginForm = Boolean(document.querySelector('form[action*="login"]'));
            const bodyText = (document.body && document.body.innerText) ? document.body.innerText : '';
            const lower = bodyText.toLowerCase();
            const phraseMatch =
                lower.includes('facebook’a giriş yap') ||
                lower.includes("facebook'a giriş yap") ||
                lower.includes('log in to facebook') ||
                lower.includes('hesabına giriş yap') ||
                lower.includes('giriş yap veya kaydol');
            return {
                hasPassInput,
                hasLoginForm,
                phraseMatch,
                height: document.body ? document.body.scrollHeight : 0
            };
        }"""
    )

    if signals.get("hasPassInput") or signals.get("hasLoginForm"):
        return True, "Giris formu / sifre alani algilandi"
    if signals.get("phraseMatch") and (signals.get("height") or 0) <= 1050:
        return True, "Giris duvarina ait metin ve dar sayfa yuksekligi algilandi"
    return False, ""


async def dismiss_overlays(page) -> None:
    for label in [
        "Tüm çerezlere izin ver",
        "Allow all cookies",
        "Kapat",
        "Close",
        "Şimdi değil",
        "Not now",
    ]:
        btn = page.get_by_role("button", name=label)
        if await btn.count() > 0:
            try:
                await btn.first.click(timeout=1200)
                await asyncio.sleep(0.6)
            except Exception:
                pass


async def collect_candidate_urls(page) -> tuple[list[str], bool]:
    collected = []
    seen = set()
    hit_login_wall = False

    async def snapshot_urls() -> None:
        dom_srcs: list[str] = await page.evaluate(
            """() => {
                const imgs = Array.from(document.querySelectorAll('img'));
                return imgs
                    .map(img => img.currentSrc || img.getAttribute('src') || img.getAttribute('data-src') || '')
                    .filter(Boolean);
            }"""
        )
        page_html = await page.content()
        combined = dom_srcs + extract_urls_from_html(page_html)
        for raw_url in combined:
            url = normalize_url(raw_url)
            if not url.startswith("http") or is_skippable_url(url):
                continue
            if url not in seen:
                seen.add(url)
                collected.append(url)

    await snapshot_urls()

    is_wall, reason = await detect_login_wall(page)
    if is_wall:
        hit_login_wall = True
        print(f"UYARI: Login duvari tespit edildi -> {reason}")

    prev_height = 0
    stagnant_rounds = 0

    for step in range(SCROLL_STEPS):
        await dismiss_overlays(page)
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await asyncio.sleep(SCROLL_PAUSE_SEC)
        await snapshot_urls()

        current_height: int = await page.evaluate("document.body.scrollHeight")
        print(
            f"Adim {step + 1}/{SCROLL_STEPS} - Toplam aday URL: {len(collected)} - Yukseklik: {current_height}"
        )

        is_wall, reason = await detect_login_wall(page)
        if is_wall:
            hit_login_wall = True
            print(f"UYARI: Scroll sirasinda login duvari algilandi ({reason}); daha fazla scroll durduruluyor.")
            break

        if current_height <= 950 and len(collected) > 0 and step >= 2:
            hit_login_wall = True
            print("UYARI: Sayfa yuksekligi 950px seviyesine dustu (muhtemel giris/engel katmani); erken cikiliyor.")
            break

        if current_height == prev_height:
            stagnant_rounds += 1
            if stagnant_rounds >= 2:
                break
        else:
            stagnant_rounds = 0
            prev_height = current_height

    return collected, hit_login_wall


async def run_scraper_and_download() -> int:
    fb_cookie = os.getenv("FB_COOKIE", "").strip()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest()
    known_hashes = set(manifest.get("hashes", []))
    entries: list[dict] = list(manifest.get("entries", []))
    known_filenames = {
        item.get("filename")
        for item in entries
        if isinstance(item, dict) and item.get("filename")
    }

    for p in sorted(OUTPUT_DIR.iterdir(), key=lambda x: x.name):
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
            if p.name not in known_filenames:
                entries.append(
                    {
                        "filename": p.name,
                        "sha256": None,
                        "added_at": datetime.fromtimestamp(
                            p.stat().st_mtime, tz=timezone.utc
                        ).isoformat(),
                    }
                )
                known_filenames.add(p.name)

    added = 0
    skipped_small = 0
    failed_count = 0

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = await browser.new_context(
            viewport={"width": 1440, "height": 900},
            locale="tr-TR",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )

        if fb_cookie:
            parsed_cookies = parse_cookie_header(fb_cookie)
            if parsed_cookies:
                await context.add_cookies(parsed_cookies)
        else:
            print("Uyari: FB_COOKIE tanimli degil; Facebook giris duvarina takilabilir.")

        page = await context.new_page()
        page.set_default_timeout(30000)

        await page.goto(TARGET_URL, wait_until="domcontentloaded")
        await asyncio.sleep(3.0)
        await dismiss_overlays(page)

        urls, hit_login_wall = await collect_candidate_urls(page)
        print(f"Toplanan benzersiz aday URL sayisi: {len(urls)}")
        if hit_login_wall and not fb_cookie:
            print("Bilgi: Daha fazla gecmis gorsel icin GitHub Secrets icinde FB_COOKIE tanimlayabilirsin.")
        elif hit_login_wall and fb_cookie:
            print("Bilgi: FB_COOKIE tanimli oldugu halde login duvari goruldu; cerez suresi dolmus olabilir.")

        new_entries: list[dict] = []
        for url in urls:
            full_url = urljoin(TARGET_URL, url)
            try:
                resp = await context.request.get(
                    full_url,
                    headers={"Referer": TARGET_URL},
                    timeout=30000,
                )
                if not resp.ok:
                    failed_count += 1
                    continue

                content = await resp.body()
                if len(content) < 8000:
                    skipped_small += 1
                    continue

                dims = get_valid_dimensions(content, MIN_DIMENSION)
                if dims is None:
                    skipped_small += 1
                    continue

                digest = hashlib.sha256(content).hexdigest()
                if digest in known_hashes:
                    continue

                content_type = resp.headers.get("content-type", "")
                ext = detect_extension(content_type, full_url)
                filename = f"{digest[:12]}{ext}"
                out_path = OUTPUT_DIR / filename
                out_path.write_bytes(content)

                added_iso = datetime.now(timezone.utc).isoformat()
                known_hashes.add(digest)
                new_entries.append(
                    {
                        "filename": filename,
                        "sha256": digest,
                        "added_at": added_iso,
                    }
                )
                added += 1
                print(f"Yeni foto kaydedildi: {out_path} ({dims[0]}x{dims[1]})")
            except Exception as exc:
                failed_count += 1
                print(f"Indirme hatasi ({full_url}): {exc}")

        await browser.close()

    manifest["hashes"] = sorted(known_hashes)
    manifest["entries"] = new_entries + entries
    save_manifest(manifest)
    print(f"Elenen kucuk/gecersiz gorsel sayisi: {skipped_small}")
    print(f"Basarisiz indirme sayisi: {failed_count}")
    return added


def main() -> None:
    added = asyncio.run(run_scraper_and_download())
    print(f"Tamamlandi. Yeni eklenen foto sayisi: {added}")


if __name__ == "__main__":
    main()