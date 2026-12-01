import re


CAPTION_SOURCE = "TL.lyrics.forEach((l, n) => {"
CAPTION_PATCH = CAPTION_SOURCE + "\n      l = MVReview.lyricData(l, n); if (!l) return;"


def renderer_response(name, text):
    if name == "MV渲染器.html":
        return text.replace("</head>", """
<script src="/renderer-bridge.js"></script>
<style>
html, body { background: #000; overflow: hidden; }
#wrap { width: 100vw; max-width: none; margin: 0; padding: 0; }
#out { width: 100vw; height: 100vh; aspect-ratio: auto; border-radius: 0; }
#wrap > :not(#out) { display: none !important; }
</style>
</head>""", 1)
    if name == "app.js":
        text = text.replace("st.actx.decodeAudioData(await (await readFile(TL.audio)).arrayBuffer())",
                            "MVReview.decodeAudio(st.actx, TL.audio, readFile, true)")
        text = text.replace("st.actx.decodeAudioData(await (await readFile(path)).arrayBuffer())",
                            "MVReview.decodeAudio(st.actx, path, readFile, false)")
        text = text.replace("function draw(t) {", "function draw(t) {\n    MVReview.beginFrame(t);", 1)
        text = text.replace("if (window.cueDraw) window.cueDraw();",
                            "if (window.cueDraw) window.cueDraw();\n    MVReview.endFrame();", 1)
        return text.replace("if (st.http) loadAll();", "$('hud').checked = false;\n  if (st.http) loadAll();", 1)
    if name == "gfx.js":
        text = re.sub(r"(const sh = force \|\| shotAt\(t\);)", r"\1 if (!snap) MVReview.markShot(sh);", text, count=1)
        for function in ("drawImg", "drawText"):
            pattern = rf"(function {function}\(x, L, t\) \{{)"
            text = re.sub(pattern, r"\1" + "\n    L = MVReview.layer(x, L); if (!L) return;", text, count=1)
        text = text.replace("FX[L.type](x, L, t);", "const layer = MVReview.layer(x, L); if (layer) FX[L.type](x, layer, t);")
        text = text.replace(CAPTION_SOURCE, CAPTION_PATCH, 1)
        text = text.replace("L.items.forEach((it, pi) => {",
                            "x.save(); MVReview.positionLyric(x, L.id);\n      L.items.forEach((it, pi) => {", 1)
        text = text.replace("if (inWorld) x.restore();", "x.restore(); if (inWorld) x.restore();", 1)
        return text.replace("return { init(tl, imgs)", "return { resetReviewLyrics() { subPrep = null; }, init(tl, imgs)", 1)
    if name == "neon_sub.js":
        text = text.replace(CAPTION_SOURCE, CAPTION_PATCH, 1)
        text = text.replace("EXT.subPrep = () =>", "EXT.resetReviewLyrics = () => { prep = null; };\n  EXT.subPrep = () =>", 1)
        return text.replace("if (L.mode === 'hero') drawHero(x, L, t);\n      else if (L.mode === 'whisper') drawWhisper(x, L, t);\n      else drawKinetic(x, L, t);",
                            "x.save(); MVReview.positionLyric(x, L.id);\n"
                            "      if (L.mode === 'hero') drawHero(x, L, t);\n"
                            "      else if (L.mode === 'whisper') drawWhisper(x, L, t);\n"
                            "      else drawKinetic(x, L, t);\n      x.restore();", 1)
    if name == "neon_p5.js":
        text = text.replace("const P = palAt(L.t);\n      if (L.mode === 'hero')",
                            "const P = palAt(L.t);\n      x.save(); MVReview.positionLyric(x, L.id);\n      if (L.mode === 'hero')", 1)
        return text.replace("else (P.k === 'p3' ? kineticP3 : kineticP5)(x, L, t, P);",
                            "else (P.k === 'p3' ? kineticP3 : kineticP5)(x, L, t, P);\n      x.restore();", 1)
    return text
