from datetime import datetime, timezone
import html
import json
from pathlib import Path
from PIL import Image, UnidentifiedImageError

PHOTOS_DIR = Path("photos")
MANIFEST_PATH = PHOTOS_DIR / "manifest.json"
OUTPUT_HTML = PHOTOS_DIR / "index.html"
OUTPUT_JSON = PHOTOS_DIR / "gallery.json"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def get_image_dimensions(path: Path) -> tuple[int | None, int | None]:
    try:
        with Image.open(path) as im:
            width, height = im.size
            return int(width), int(height)
    except (UnidentifiedImageError, OSError) as exc:
        print(f"Boyut okunamadi ({path.name}): {exc}")
        return None, None


def load_manifest_entries() -> list[dict]:
    if not MANIFEST_PATH.exists():
        return []
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        entries = data.get("entries", [])
        return entries if isinstance(entries, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def load_existing_gallery() -> dict | None:
    if not OUTPUT_JSON.exists():
        return None
    try:
        return json.loads(OUTPUT_JSON.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def get_ordered_images() -> list[tuple[Path, str | None]]:
    disk_images = {
        p.name: p
        for p in PHOTOS_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    }

    ordered: list[tuple[Path, str | None]] = []
    seen_names: set[str] = set()

    for entry in reversed(load_manifest_entries()):
        if not isinstance(entry, dict):
            continue
        filename = entry.get("filename")
        if not filename or filename not in disk_images or filename in seen_names:
            continue
        ordered.append((disk_images[filename], entry.get("added_at")))
        seen_names.add(filename)

    for filename in sorted(disk_images.keys()):
        if filename not in seen_names:
            ordered.append((disk_images[filename], None))
            seen_names.add(filename)

    return ordered


def build_html(items: list[dict]) -> str:
    cards = []
    for item in items:
        safe_name = html.escape(item["filename"])
        width = item.get("width")
        height = item.get("height")
        dim_label = f"{width}x{height}" if width and height else safe_name
        cards.append(
            f"""      <a class="card" href="{safe_name}" target="_blank" rel="noopener noreferrer">
        <img src="{safe_name}" alt="{safe_name}" loading="lazy" />
        <span title="{safe_name}">{safe_name} · {html.escape(dim_label)}</span>
      </a>"""
        )

    cards_html = "\n".join(cards) if cards else '      <p class="empty">Henüz görsel bulunmuyor.</p>'

    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>AHEF Duyuru Fotoğrafları</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 24px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #f5f7fa;
      color: #1f2937;
    }}
    header {{
      max-width: 1200px;
      margin: 0 auto 24px;
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 12px;
      flex-wrap: wrap;
    }}
    h1 {{
      margin: 0;
      font-size: 1.5rem;
    }}
    .count {{
      color: #4b5563;
      font-size: 0.95rem;
    }}
    .grid {{
      max-width: 1200px;
      margin: 0 auto;
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
      gap: 16px;
    }}
    .card {{
      display: flex;
      flex-direction: column;
      background: #ffffff;
      border: 1px solid #e5e7eb;
      border-radius: 10px;
      overflow: hidden;
      text-decoration: none;
      color: inherit;
      transition: transform 0.15s ease, box-shadow 0.15s ease;
    }}
    .card:hover {{
      transform: translateY(-2px);
      box-shadow: 0 8px 20px rgba(0, 0, 0, 0.06);
    }}
    .card img {{
      width: 100%;
      height: 180px;
      object-fit: cover;
      display: block;
      background: #eef2f7;
    }}
    .card span {{
      padding: 10px 12px;
      font-size: 0.85rem;
      color: #374151;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .empty {{
      color: #6b7280;
    }}
  </style>
</head>
<body>
  <header>
    <h1>AHEF Duyuru Fotoğrafları</h1>
    <div class="count">Toplam: {len(items)} görsel</div>
  </header>
  <main class="grid">
{cards_html}
  </main>
</body>
</html>
"""


def main() -> None:
    PHOTOS_DIR.mkdir(parents=True, exist_ok=True)

    ordered_images = get_ordered_images()
    items = []

    for index, (img_path, added_at) in enumerate(ordered_images, start=1):
        stat = img_path.stat()
        width, height = get_image_dimensions(img_path)
        items.append(
            {
                "order": index,
                "filename": img_path.name,
                "url": img_path.name,
                "width": width,
                "height": height,
                "size_bytes": stat.st_size,
                "added_at": added_at,
            }
        )

    existing = load_existing_gallery()
    existing_images = existing.get("images") if isinstance(existing, dict) else None
    existing_updated_at = existing.get("updated_at") if isinstance(existing, dict) else None

    if existing_images == items and existing_updated_at and OUTPUT_HTML.exists():
        print("Gorsel listesinde degisiklik yok; gallery.json ve index.html guncellenmedi.")
        return

    gallery_payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(items),
        "images": items,
    }

    OUTPUT_JSON.write_text(
        json.dumps(gallery_payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    OUTPUT_HTML.write_text(build_html(items), encoding="utf-8")
    print(f"Galeri ve JSON guncellendi: {OUTPUT_HTML}, {OUTPUT_JSON} ({len(items)} gorsel)")


if __name__ == "__main__":
    main()
