"""Bouwt één HTML-bestand met de echte schermen en een nagebootste server.

    python demo/build.py uitvoer.html
"""
import base64
import io
import re
import sys
from pathlib import Path

import segno

HERE = Path(__file__).parent
SRC = HERE.parent / "static" / "leden"


def script(name):
    text = (SRC / f"{name}.js").read_text()
    text = re.sub(r"^import .*\n", "", text, flags=re.M).replace("export ", "")
    text = re.sub(r"location\.href = (.+?)(?=;| \}|\n)", r"go(\1)", text)
    text = text.replace("location.reload()", "go('#opnieuw')").replace("document.addEventListener(", "listen(document, ")
    return text.replace("addEventListener('hashchange'", "listen(window, 'hashchange'")


css = (SRC / "style.css").read_text()
dark = re.search(r"@media\(prefers-color-scheme:dark\)\{:root\{(.*?)\}\}", css, re.S).group(1)
light = re.search(r":root\{(.*?)\}", css, re.S).group(1)
css = css.replace("*{box-sizing", f":root[data-theme=light]{{{light}}}:root[data-theme=dark]{{{dark}}}\n*{{box-sizing", 1)
buf = io.BytesIO()
segno.make("demo-1", error="m").save(buf, kind="svg", scale=8, border=2, light="white")
qr = "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode()

views = "\n".join(f"SCREENS.{n} = async () => {{\n{script(n)}\n}}" for n in ("admin", "member", "widget"))
out = (HERE / "shell.html").read_text()
for key, value in {"/*CSS*/": css, "/*COMMON*/": script("common"), "/*MOCK*/": (HERE / "mock.js").read_text(),
                   "/*VIEWS*/": views.replace("/api/my/qr.svg", qr)}.items():
    out = out.replace(key, value)
Path(sys.argv[1]).write_text(out)
print(f"{len(out) // 1024} kB")
