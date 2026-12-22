#!/usr/bin/env python3
"""Generates the website in English (web/), Spanish (web/es/) and Portuguese (web/pt/) from the templates and manuals.

The English site used to live in web/en/: that folder now only holds redirects to the root, so old links keep working.

    .venv/bin/python web/build.py

The documentation comes from docs/manual/MANUAL*.md: edit the manual and run this script again.
Template texts are written in Spanish between [[double brackets]]; their translations are in web/i18n.json
({Spanish: [English, Portuguese]}). If one is missing, the script stops.
Requires markdown-it-py and pillow.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import tomllib
from pathlib import Path
from urllib.parse import unquote

from markdown_it import MarkdownIt
from PIL import Image

WEB = Path(__file__).resolve().parent
ROOT = WEB.parent
MANUAL = ROOT / "docs" / "manual"
REPO = "https://github.com/adavidarevalo/Vektor-odb"

SITE = "https://adavidarevalo.github.io/Vektor-odb/"
LANGS = {"en": ("English", "", "MANUAL.en.md"), "es": ("Español", "es/", "MANUAL.md"), "pt": ("Português", "pt/", "MANUAL.pt.md")}
CATALOG: dict[str, list[str]] = json.loads((WEB / "i18n.json").read_text(encoding="utf-8"))
JS_TEXTS = ("La primera versión pública aún no está publicada.", "Ver Releases en GitHub", "Windows, macOS con chip M y Linux",
            "macOS, chip M", "Copiar", "Copiado", "No se pudo")

DLICON = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" '
          'stroke-linejoin="round" aria-hidden="true"><path d="M12 4v11m-5-5 5 5 5-5M5 20h14"/></svg>')
HEAD = """<!--SEO-->
<link rel="icon" href="{{BASE}}img/icon.svg" type="image/svg+xml">
{{ALTERNATES}}
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Archivo:wght@650&family=Hanken+Grotesk:wght@400;600;650&family=JetBrains+Mono:wght@500;650&display=swap">
<link rel="stylesheet" href="{{BASE}}styles.css">"""
TOP = """<a class="skip" href="#main">[[Saltar al contenido]]</a>
<header class="top"><div class="wrap">
  <a class="brand" href="./"><img src="{{BASE}}img/icon.svg" width="34" height="34" alt="">Vektor OBD</a><span class="chip">v{{VERSION}}</span>
  <nav aria-label="[[Principal]]"><a href="{{HOME}}#funciones">[[Funciones]]</a><a href="{{HOME}}#especificaciones">[[Especificaciones]]</a><a href="docs.html"{{CURRENT}}>[[Documentación]]</a><a href="{{REPO}}">GitHub</a></nav>
  <nav class="lang" aria-label="[[Idioma]]">{{SWITCH}}</nav>
  <a class="btn main" href="{{HOME}}#descargar">{{DLICON}}[[Descargar]]</a>
</div></header>"""
FOOT = """<footer class="foot"><div class="wrap"><span>Vektor OBD · [[Licencia MIT]]</span>
<nav aria-label="[[Pie]]"><a href="docs.html">[[Documentación]]</a><a href="docs.html#{{A17}}">[[Privacidad]]</a><a href="{{REPO}}">GitHub</a></nav></div></footer>
<script>const T = {{JSTEXTS}};</script>"""


def tr(text: str, lang: str) -> str:
    if text not in CATALOG:
        raise SystemExit(f"Missing translation in web/i18n.json: {text!r}")
    return text if lang == "es" else CATALOG[text][lang == "pt"]


def slug(text: str) -> str:
    """Same anchor GitHub generates, so the manual's internal links keep working."""
    return re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")


def webp(src: Path, name: str) -> tuple[int, int]:
    with Image.open(src) as im:
        im.convert("RGB").save(WEB / "img" / name, "WEBP", quality=86, method=6)
        return im.size


def clean_manual(text: str) -> str:
    """Remove what only applies to the author's machine and the index, which the website puts in the side bar."""
    text = re.sub(r" (?:La ruta tiene un espacio, así que va entre comillas|The path has a space, so it goes in quotes"
                  r"|O caminho tem um espaço, então vai entre aspas):", "", text)
    text = re.sub(r", (?:o usa la ruta completa entre comillas|or use the full path in quotes|ou use o caminho completo entre aspas)",
                  "", text)
    text = re.sub(r'cd "/home/[^"]*/vektor-obd"', "cd vektor-obd", text)
    return re.sub(r"^## (?:Contenido|Contents|Conteúdo)\n.*?(?=^## )", "", text, flags=re.DOTALL | re.MULTILINE)


def render_manual(lang: str) -> tuple[str, list[tuple[str, str, str]]]:
    """HTML of the manual and its index: (h2/h3 tag, anchor, title)."""
    base = "../" if LANGS[lang][1] else ""
    manual_pages = {name: f"{base}{folder}docs.html" for _, folder, name in LANGS.values()}
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    tokens = md.parse(clean_manual((MANUAL / LANGS[lang][2]).read_text(encoding="utf-8")))
    toc: list[tuple[str, str, str]] = []
    for i, tok in enumerate(tokens):
        if tok.type == "heading_open":
            plain = "".join(c.content for c in tokens[i + 1].children or [] if c.type in ("text", "code_inline"))
            tok.attrSet("id", slug(plain))
            if tok.tag in ("h2", "h3"):
                toc.append((tok.tag, slug(plain), plain))
        for child in tok.children or []:
            if child.type == "image":
                src = Path(str(child.attrGet("src")))
                name = f"{src.stem}.webp" if lang == "es" else f"{lang}-{src.stem}.webp"
                width, height = webp(MANUAL / src, name)
                child.attrs = {"src": f"{base}img/{name}", "alt": "", "width": width, "height": height, "loading": "lazy"}
            elif child.type == "link_open":
                href = str(child.attrGet("href"))
                if href in manual_pages:
                    child.attrSet("href", manual_pages[href])
                elif not re.match(r"[a-z]+:|#", href):
                    child.attrSet("href", f"{REPO}/blob/master/docs/manual/{href}")
    out = md.renderer.render(tokens, md.options, {})
    out = out.replace("<table>", '<div class="tw"><table>').replace("</table>", "</table></div>")
    out = out.replace("<pre>", '<div class="code"><pre>').replace("</pre>", "</pre></div>")
    return out, toc


def seo(page: str, lang: str, url: str, image: str, docs: bool, version: str) -> str:
    """Open Graph tags and JSON-LD, taken from the page's own title and description so they never disagree."""
    title = html.unescape(re.search(r"<title>(.*?)</title>", page)[1])
    desc = html.unescape(re.search(r'<meta name="description" content="(.*?)">', page)[1])
    home = f"{SITE}{LANGS[lang][1]}"
    org = {"@type": "Organization", "@id": f"{SITE}#org", "name": "Vektor OBD", "url": SITE, "logo": f"{SITE}img/icon.svg",
           "sameAs": [REPO]}
    if docs:
        graph: list[dict[str, object]] = [
            org,
            {"@type": "TechArticle", "@id": f"{url}#article", "headline": title, "description": desc, "inLanguage": lang,
             "url": url, "image": image, "author": {"@id": f"{SITE}#org"}, "publisher": {"@id": f"{SITE}#org"},
             "about": {"@id": f"{SITE}#app"}},
            {"@type": "BreadcrumbList", "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "Vektor OBD", "item": home},
                {"@type": "ListItem", "position": 2, "name": tr("Documentación", lang), "item": url}]},
        ]
    else:
        graph = [
            org,
            {"@type": "WebSite", "@id": f"{SITE}#web", "url": SITE, "name": "Vektor OBD", "inLanguage": list(LANGS),
             "publisher": {"@id": f"{SITE}#org"}},
            {"@type": "SoftwareApplication", "@id": f"{SITE}#app", "name": "Vektor OBD", "url": home, "description": desc,
             "applicationCategory": "UtilitiesApplication", "operatingSystem": "Windows 10, Windows 11, macOS (Apple silicon), Ubuntu 24.04",
             "softwareVersion": version, "downloadUrl": f"{REPO}/releases/latest", "image": image, "inLanguage": list(LANGS),
             "license": "https://opensource.org/licenses/MIT", "isAccessibleForFree": True,
             "offers": {"@type": "Offer", "price": 0, "priceCurrency": "USD"}, "publisher": {"@id": f"{SITE}#org"}},
        ]
    ld = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False, indent=1).replace("</", "<\\/")
    og = {"og:type": "article" if docs else "website", "og:site_name": "Vektor OBD", "og:title": title, "og:description": desc,
          "og:url": url, "og:image": image, "og:locale": {"es": "es_ES", "en": "en_US", "pt": "pt_BR"}[lang]}
    tags = "\n".join(f'<meta property="{k}" content="{html.escape(v)}">' for k, v in og.items())
    return f'{tags}\n<meta name="twitter:card" content="summary_large_image">\n<script type="application/ld+json">\n{ld}\n</script>'


LLMS = """# Vektor OBD

> {summary}

Key facts:
- Reads live data, engine codes, freeze frame, Mode 06 results and codes from other modules such as airbag (SRS), ABS and TPMS (UDS and KWP2000).
- Can clear codes only after the user confirms. It does not code or program modules or run active tests; the AI copilot cannot clear anything.
- Works offline. Only AI requests, new NHTSA lookups, community profile downloads and API key checks need the internet.
- By default the VIN is anonymized before it is sent to an AI provider. The full VIN goes to NHTSA's public vPIC service to decode it (skipped with --offline).
- Includes a vehicle simulator. The screenshots and the example on the home page come from the simulator, not from a real car.
- Built for the vLinker FS USB. Other adapters are not confirmed to work.
- Version {version}, MIT license, Python 3.11+ and PySide6.

## Main pages
- [Home]({site}): features, specifications and download
- [User manual]({site}docs.html): installation and every screen
- [Releases]({repo}/releases): installers and SHA-256 checksums
- [Source code]({repo})

## Key topics
{topics}

## Optional
- [Inicio en español]({site}es/) · [Manual en español]({site}es/docs.html)
- [Início em português]({site}pt/) · [Manual em português]({site}pt/docs.html)
"""
LLMS_TOPICS = ("2. ", "8.1 ", "11. ", "14. ", "17. ", "18. ")


def write_llms(version: str) -> None:
    """llms.txt (English, for AI agents): the summary and topic links come from the English pages, so they stay current."""
    _, toc = render_manual("en")
    topics = "\n".join(f"- [{t.split(' ', 1)[1]}]({SITE}docs.html#{a})" for _, a, t in toc if t.startswith(LLMS_TOPICS))
    page = (WEB / LANGS["en"][1] / "index.html").read_text(encoding="utf-8")
    summary = html.unescape(re.search(r'<meta name="description" content="(.*?)">', page)[1])
    (WEB / "llms.txt").write_text(LLMS.format(summary=summary, version=version, site=SITE, repo=REPO, topics=topics),
                                  encoding="utf-8")
    print("web/llms.txt")


REDIRECT = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Vektor OBD</title>
<meta name="robots" content="noindex">
<link rel="canonical" href="{url}">
<meta http-equiv="refresh" content="0; url={target}">
<script>location.replace("{target}" + location.hash)</script>
</head>
<body><p>The English site moved to <a href="{target}">{url}</a>.</p></body>
</html>
"""


def write_old_english_redirects() -> None:
    """web/en/ was the English site before English became the root: send old links (and their #anchors) there."""
    (WEB / "en").mkdir(exist_ok=True)
    for name, file in (("index", ""), ("docs", "docs.html")):
        (WEB / "en" / f"{name}.html").write_text(REDIRECT.format(url=f"{SITE}{file}", target=f"../{file or './'}"),
                                                encoding="utf-8")
    print("web/en/index.html, web/en/docs.html  (redirects)")


def build(lang: str, version: str) -> None:
    folder = LANGS[lang][1]
    base = "../" if folder else ""
    doc, toc = render_manual(lang)
    hero_name = "hero.webp" if lang == "es" else f"hero.{lang}.webp"
    with Image.open(WEB / "img" / hero_name) as hero:
        hero_w, hero_h = hero.size
    values = {"HEAD": HEAD, "TOP": TOP, "FOOT": FOOT, "DLICON": DLICON, "VERSION": version, "REPO": REPO, "LANG": lang, "BASE": base,
              "HERO": hero_name, "HW": str(hero_w), "HH": str(hero_h), "DOC": doc,
              "TOC": "".join(f'<a class="l{tag[1]}" href="#{anchor}">{html.escape(title)}</a>' for tag, anchor, title in toc),
              "A2": next(a for _, a, t in toc if t.startswith("2. ")), "A17": next(a for _, a, t in toc if t.startswith("17. ")),
              "JSTEXTS": json.dumps({t: tr(t, lang) for t in JS_TEXTS}, ensure_ascii=False)}
    for name in ("index", "docs"):
        docs = name == "docs"
        file = "docs.html" if docs else ""
        values["HOME"] = "./" if docs else ""
        values["CURRENT"] = ' aria-current="page"' if docs else ""
        values["ALTERNATES"] = "\n".join(f'<link rel="alternate" hreflang="{code}" href="{SITE}{path}{file}">'
                                         for code, path in [*((c, v[1]) for c, v in LANGS.items()), ("x-default", "")])
        values["SWITCH"] = "".join(
            f'<a href="{(base + path or "./") if name == "index" else base + path + "docs.html"}" lang="{code}" hreflang="{code}" title="{label}"'
            f'{" aria-current=" + chr(34) + "true" + chr(34) if code == lang else ""}>{code.upper()}</a>'
            for code, (label, path, _) in LANGS.items())
        page = (WEB / f"{name}.src.html").read_text(encoding="utf-8")
        for _ in range(2):      # HEAD, TOP and FOOT contain {{variables}} in turn
            page = re.sub(r"\{\{(\w+)\}\}", lambda m: values[m[1]], page)
        page = re.sub(r"\[\[(.+?)\]\]", lambda m: html.escape(tr(m[1], lang)), page)
        page = page.replace("<!--SEO-->", seo(page, lang, f"{SITE}{folder}{file}", f"{SITE}img/{hero_name}", docs, version))
        if "/home/" in page:
            raise SystemExit(f"{folder}{name}.html contains a personal path (/home/…): fix the manual or clean_manual()")
        ids = set(re.findall(r'id="([^"]+)"', page))
        broken = {h for h in re.findall(r'href="#([^"]+)"', page) if unquote(h) not in ids}
        if broken:
            raise SystemExit(f"{folder}{name}.html has broken internal links: {sorted(broken)}")
        (WEB / folder).mkdir(exist_ok=True)
        (WEB / folder / f"{name}.html").write_text(page, encoding="utf-8")
        print(f"web/{folder}{name}.html  {len(page) // 1024} KB")


def main() -> None:
    shutil.copy(ROOT / "assets" / "vektor-obd-icon.svg", WEB / "img" / "icon.svg")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    for lang in LANGS:
        build(lang, version)
    write_llms(version)
    write_old_english_redirects()


if __name__ == "__main__":
    main()
