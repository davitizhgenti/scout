"""The page keeps to docs/design.md: every value comes from a token, and the colours are readable in both themes."""

import re

from scout.testing import REPO

STATIC = REPO / "scout" / "web" / "static"
TEMPLATES = REPO / "scout" / "web" / "templates"
CSS = (STATIC / "app.css").read_text()


def tokens(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", block))


def blocks():
    light = re.search(r":root \{(.*?)\n\}", CSS, re.S).group(1)
    dark = re.search(r"prefers-color-scheme: dark\) \{\s*:root \{(.*?)\}", CSS, re.S).group(1)
    return tokens(light), {**tokens(light), **tokens(dark)}


def outside_tokens() -> str:
    """The stylesheet without its token blocks."""
    css = re.sub(r":root \{.*?\n\}", "", CSS, flags=re.S)
    return re.sub(r"@media \(prefers-color-scheme: dark\) \{\s*:root \{.*?\}\s*\}", "", css, flags=re.S)


def luminance(hex_colour: str) -> float:
    h = hex_colour.lstrip("#")
    channels = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_no_raw_colours_outside_the_tokens():
    rest = outside_tokens()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", rest), "use a colour token"


def test_flat_no_shadows_gradients_or_blur():
    rest = outside_tokens()
    assert "box-shadow" not in rest and "text-shadow" not in rest
    rest = outside_tokens()
    assert "gradient" not in rest and "blur(" not in rest and "filter:" not in rest


def test_radius_motion_and_type_come_from_tokens():
    rest = outside_tokens()
    for prop, token in (("border-radius", r"var\(--r\d\)|0"), ("font-size", r"var\(--t\d+\)|inherit")):
        for value in re.findall(rf"{prop}:\s*([^;]+);", rest):
            assert re.fullmatch(token, value.strip()), f"{prop}: {value}"
    assert "transition: all" not in CSS
    for duration in re.findall(r"transition(?:-duration)?:\s*([^;]+);", rest):
        assert re.search(r"var\(--(fast|base)\)|1ms|^none$", duration.strip()), duration
    assert "prefers-reduced-motion: reduce" in CSS and "animation" not in rest


def test_the_two_themes_define_the_same_tokens_and_stay_readable():
    light, dark = blocks()
    for name, theme in (("light", light), ("dark", dark)):
        for fg, bg, floor in (("--text", "--bg", 4.5), ("--muted", "--bg", 4.5), ("--muted", "--surface", 4.5),
                              ("--text", "--surface", 4.5), ("--accent", "--bg", 4.5), ("--accent", "--surface", 4.5),
                              ("--on-accent", "--accent", 4.5), ("--ok", "--surface", 4.5), ("--warn", "--surface", 4.5),
                              ("--bad", "--surface", 4.5), ("--line-strong", "--bg", 1.4)):
            assert contrast(theme[fg], theme[bg]) >= floor, f"{name}: {fg} on {bg} is {contrast(theme[fg], theme[bg]):.2f}"


def test_templates_carry_no_styling_scripts_or_emoji():
    for path in TEMPLATES.glob("*.html"):
        text = path.read_text()
        assert " style=" not in text and "<style" not in text and not re.search(r"\son[a-z]+=", text), path.name
        assert not re.search("[\U0001F300-\U0001FAFF☀-➿]", text), f"emoji in {path.name}"
        # the browser's own chrome (theme-color) cannot read CSS variables, so its meta tags carry the --bg token values
        assert not re.search(r"#[0-9a-fA-F]{6}\b", re.sub(r"<meta name=\"theme-color\"[^>]*>", "", text)), path.name


def test_the_layout_adapts_at_the_documented_widths_and_targets_touch():
    assert "(min-width: 1100px)" in CSS and "(min-width: 700px) and (max-width: 1099px)" in CSS and "(max-width: 699px)" in CSS
    assert "--tap: 44px" in CSS and "overflow-x" not in outside_tokens()


def test_the_browser_chrome_matches_the_background_tokens():
    light, dark = blocks()
    base = (TEMPLATES / "base.html").read_text()
    assert f'content="{light["--bg"]}" media="(prefers-color-scheme: light)"' in base
    assert f'content="{dark["--bg"]}" media="(prefers-color-scheme: dark)"' in base
    manifest = (STATIC / "manifest.webmanifest").read_text()
    assert f'"background_color": "{light["--bg"]}"' in manifest and f'"theme_color": "{light["--bg"]}"' in manifest
