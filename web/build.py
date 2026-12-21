#!/usr/bin/env python3
"""Genera la web (index.html y docs.html) a partir de las plantillas y del manual en español.

    .venv/bin/python web/build.py

La documentación sale de docs/manual/MANUAL.md: edita el manual y vuelve a ejecutar este script.
Requiere markdown-it-py y pillow.
"""

from __future__ import annotations

import html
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

HEAD = """<link rel="icon" href="img/icon.svg" type="image/svg+xml">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Archivo:wght@650&family=Hanken+Grotesk:wght@400;600;650&family=JetBrains+Mono:wght@500;650&display=swap">
<link rel="stylesheet" href="styles.css">"""
DLICON = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" '
          'stroke-linejoin="round" aria-hidden="true"><path d="M12 4v11m-5-5 5 5 5-5M5 20h14"/></svg>')


def top(version: str, docs: bool) -> str:
    home = "index.html" if docs else ""
    current = ' aria-current="page"' if docs else ""
    return f"""<a class="skip" href="#main">Saltar al contenido</a>
<header class="top"><div class="wrap">
  <a class="brand" href="index.html"><img src="img/icon.svg" width="34" height="34" alt="">Vektor OBD</a><span class="chip">v{version}</span>
  <nav aria-label="Principal"><a href="{home}#funciones">Funciones</a><a href="{home}#especificaciones">Especificaciones</a><a href="docs.html"{current}>Documentación</a><a href="{REPO}">GitHub</a></nav>
  <a class="btn main" href="{home}#descargar">{DLICON}Descargar</a>
</div></header>"""


FOOT = f"""<footer class="foot"><div class="wrap"><span>Vektor OBD · Licencia MIT</span>
<nav aria-label="Pie"><a href="docs.html">Documentación</a><a href="docs.html#17-privacidad-qué-sale-a-internet">Privacidad</a><a href="{REPO}">GitHub</a></nav></div></footer>"""


def slug(text: str) -> str:
    """Mismo ancla que genera GitHub, para que los enlaces internos del manual sigan sirviendo."""
    return re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")


def webp(src: Path, name: str) -> tuple[int, int]:
    with Image.open(src) as im:
        im.convert("RGB").save(WEB / "img" / name, "WEBP", quality=86, method=6)
        return im.size


def clean_manual(text: str) -> str:
    """Quita lo que sólo vale en la máquina del autor y el índice, que la web pone en el lateral."""
    text = text.replace("Todos los comandos se ejecutan desde la carpeta del proyecto. La ruta tiene un espacio, así que va entre comillas:",
                        "Todos los comandos se ejecutan desde la carpeta del proyecto:")
    text = text.replace(", o usa la ruta completa entre comillas", "")
    text = re.sub(r'cd "/home/[^"]*/vektor-obd"', "cd vektor-obd", text)
    return re.sub(r"^## Contenido\n.*?(?=^## )", "", text, flags=re.DOTALL | re.MULTILINE)


def render_manual() -> tuple[str, str]:
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    tokens = md.parse(clean_manual((MANUAL / "MANUAL.md").read_text(encoding="utf-8")))
    toc: list[str] = []
    for i, tok in enumerate(tokens):
        if tok.type == "heading_open":
            plain = "".join(c.content for c in tokens[i + 1].children or [] if c.type in ("text", "code_inline"))
            tok.attrSet("id", slug(plain))
            if tok.tag in ("h2", "h3"):
                toc.append(f'<a class="l{tok.tag[1]}" href="#{slug(plain)}">{html.escape(plain)}</a>')
        for child in tok.children or []:
            if child.type == "image":
                src = MANUAL / str(child.attrGet("src"))
                width, height = webp(src, src.stem + ".webp")
                child.attrs = {"src": f"img/{src.stem}.webp", "alt": "", "width": width, "height": height, "loading": "lazy"}
            elif child.type == "link_open":
                href = str(child.attrGet("href"))
                if not re.match(r"[a-z]+:|#", href):
                    child.attrSet("href", f"{REPO}/blob/master/docs/manual/{href}")
    out = md.renderer.render(tokens, md.options, {})
    out = out.replace("<table>", '<div class="tw"><table>').replace("</table>", "</table></div>")
    out = out.replace("<pre>", '<div class="code"><pre>').replace("</pre>", "</pre></div>")
    return out, "".join(toc)


def main() -> None:
    (WEB / "img").mkdir(exist_ok=True)
    shutil.copy(ROOT / "assets" / "vektor-obd-icon.svg", WEB / "img" / "icon.svg")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    with Image.open(WEB / "img" / "hero.webp") as hero:
        hero_w, hero_h = hero.size
    doc, toc = render_manual()
    common = {"HEAD": HEAD, "FOOT": FOOT, "DLICON": DLICON, "VERSION": version, "REPO": REPO,
              "HW": str(hero_w), "HH": str(hero_h), "TOC": toc, "DOC": doc}
    for name in ("index", "docs"):
        page = (WEB / f"{name}.src.html").read_text(encoding="utf-8").replace("{{TOP}}", top(version, name == "docs"))
        page = re.sub(r"\{\{(\w+)\}\}", lambda m: common[m[1]], page)
        if "/home/" in page:
            raise SystemExit(f"{name}.html contiene una ruta personal (/home/…): corrige el manual o clean_manual()")
        ids = set(re.findall(r'id="([^"]+)"', page))
        broken = {h for h in re.findall(r'href="#([^"]+)"', page) if unquote(h) not in ids}
        if broken:
            raise SystemExit(f"{name}.html tiene enlaces internos rotos: {sorted(broken)}")
        (WEB / f"{name}.html").write_text(page, encoding="utf-8")
        print(f"web/{name}.html  {len(page) // 1024} KB")


if __name__ == "__main__":
    main()
