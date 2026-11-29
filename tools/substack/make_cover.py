#!/usr/bin/env python3
"""Generate 1200x672 (rendered at 2400x1344) covers for substack/zh and substack/en."""
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

DIE_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="-60 -60 1430 1260" width="1430" height="1260">
<rect x="-60" y="-60" width="1430" height="1260" rx="36" fill="#111111"/>
<rect x="5" y="-10" width="1315" height="1150" fill="#2a2926"/>
<rect x="19" y="4" width="1287" height="38" fill="#3b3a36"/>
<rect x="19" y="52" width="39" height="127" fill="#3b3a36"/>
<rect x="70" y="56" width="190" height="124" fill="#5F7491"/>
<rect x="274" y="56" width="190" height="124" fill="#5F7491"/>
<rect x="478" y="56" width="190" height="124" fill="#5F7491"/>
<rect x="682" y="56" width="190" height="124" fill="#5F7491"/>
<rect x="886" y="56" width="190" height="124" fill="#5F7491"/>
<rect x="1090" y="56" width="190" height="124" fill="#5F7491"/>
<rect x="34" y="192" width="194" height="126" fill="#5F7491"/>
<rect x="240" y="192" width="188" height="126" fill="#5F7491"/>
<rect x="440" y="192" width="444" height="126" fill="#5F7491"/>
<rect x="896" y="192" width="190" height="126" fill="#5F7491"/>
<rect x="1098" y="192" width="193" height="126" fill="#5F7491"/>
<rect x="896" y="330" width="190" height="121" fill="#5F7491"/>
<rect x="1098" y="330" width="193" height="121" fill="#5F7491"/>
<rect x="430" y="330" width="216" height="71" fill="#3b3a36"/>
<rect x="704" y="330" width="176" height="71" fill="#3b3a36"/>
<rect x="462" y="412" width="184" height="72" fill="#3b3a36"/>
<rect x="704" y="412" width="176" height="72" fill="#3b3a36"/>
<rect x="656" y="330" width="38" height="154" fill="#3b3a36"/>
<rect x="36" y="344" width="115" height="117" fill="#94675A"/>
<rect x="162" y="339" width="114" height="119" fill="#94675A"/>
<rect x="286" y="336" width="130" height="125" fill="#94675A"/>
<rect x="36" y="474" width="192" height="132" fill="#94675A"/>
<rect x="240" y="474" width="156" height="132" fill="#94675A"/>
<rect x="408" y="504" width="243" height="102" fill="#94675A"/>
<rect x="39" y="616" width="117" height="115" fill="#94675A"/>
<rect x="471" y="616" width="115" height="112" fill="#94675A"/>
<rect x="166" y="626" width="142" height="222" fill="#94675A"/>
<rect x="318" y="626" width="143" height="222" fill="#94675A"/>
<rect x="596" y="649" width="60" height="82" fill="#94675A"/>
<rect x="672" y="676" width="154" height="75" fill="#94675A"/>
<rect x="672" y="762" width="154" height="74" fill="#94675A"/>
<rect x="472" y="742" width="188" height="94" fill="#94675A"/>
<rect x="492" y="848" width="92" height="76" fill="#94675A"/>
<rect x="596" y="848" width="92" height="76" fill="#94675A"/>
<rect x="700" y="848" width="92" height="76" fill="#94675A"/>
<rect x="804" y="848" width="92" height="76" fill="#94675A"/>
<rect x="169" y="1026" width="1127" height="100" fill="#3b3a36"/>
<rect x="914" y="474" width="382" height="534" fill="#2f2e2b"/>
<text x="662" y="255" font-size="70" font-weight="700" font-family="NotoSC" fill="#F6F5F1" text-anchor="middle" dominant-baseline="central" letter-spacing="4">GPU</text>
<text x="230" y="540" font-size="70" font-weight="700" font-family="NotoSC" fill="#F6F5F1" text-anchor="middle" dominant-baseline="central" letter-spacing="4">CPU</text>
<rect x="163" y="859" width="298" height="152" fill="#FFC400"/>
<rect x="28.0" y="747.0" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="62.0" y="747.0" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="96.0" y="747.0" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="130.0" y="747.0" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="28.0" y="793.5" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="62.0" y="793.5" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="96.0" y="793.5" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="130.0" y="793.5" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="28.0" y="840.0" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="62.0" y="840.0" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="96.0" y="840.0" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="130.0" y="840.0" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="28.0" y="886.5" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="62.0" y="886.5" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="96.0" y="886.5" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="130.0" y="886.5" width="26.0" height="36.5" fill="#FFC400"/>
<rect x="28.0" y="947.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="62.0" y="947.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="96.0" y="947.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="130.0" y="947.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="28.0" y="994.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="62.0" y="994.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="96.0" y="994.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="130.0" y="994.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="28.0" y="1041.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="62.0" y="1041.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="96.0" y="1041.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="130.0" y="1041.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="28.0" y="1088.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="62.0" y="1088.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="96.0" y="1088.0" width="26.0" height="37.0" fill="#FFC400"/>
<rect x="130.0" y="1088.0" width="26.0" height="37.0" fill="#FFC400"/>
<text x="312" y="936" font-size="112" font-weight="900" font-family="NotoSC" fill="#111111" text-anchor="middle" dominant-baseline="central" letter-spacing="2">ANE</text>
</svg>"""


def build_html(kicker: str, l1: str, l2: str, l3: str, sub: str, font_size: int = 94) -> str:
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><style>
@font-face{{font-family:NotoSC;src:url("file:///Volumes/MacoutDsik/Clip/ANE科普/封面/v2/NotoSansSC-VF.ttf");font-weight:100 900}}
html,body{{margin:0;background:#F6F5F1}}
.c{{position:relative;overflow:hidden;width:1200px;height:672px;background:#F6F5F1;font-family:NotoSC,"PingFang SC",sans-serif;color:#111111}}
.k{{position:absolute;left:56px;top:44px;font-size:33px;font-weight:600;color:#55534d;letter-spacing:.02em}}
.rule{{position:absolute;left:56px;top:106px;width:1088px;height:4px;background:#111111}}
.big{{position:absolute;left:52px;top:156px;font-size:{font_size}px;font-weight:900;line-height:1.10;letter-spacing:-.02em}}
.big .y{{display:inline-block;background:#FFC400;line-height:1.05;padding:4px 16px 10px;margin:14px 0 0 -16px}}
.sub{{position:absolute;left:56px;top:576px;font-size:25px;font-weight:600;color:#55534d;letter-spacing:.01em}}
.die{{position:absolute;left:696px;top:174px;transform:scale(.335);transform-origin:0 0}}
</style></head><body>
<div class="c"><div class="die">{DIE_SVG}</div>
<div class="k">{kicker}</div><div class="rule"></div>
<div class="big">{l1}<br>{l2}<br><span class="y">{l3}</span></div>
<div class="sub">{sub}</div></div>
</body></html>
"""


VARIANTS = [
    # Chinese covers
    ("zh/cover_part1", "Apple M6 神经网络引擎（ANE）解析 · 上篇", "双引擎架构", "算力、带宽", "与应用实测", "32 NE · 2.58 GHz · 39.5 TFLOPS FP16 · 150 GB/s", 94),
    ("zh/cover_part1_alt", "Apple M6 Neural Engine · 算力、带宽与应用实测", "Apple M6", "神经网络引擎", "解析 · 上篇", "32 NE · 2.58 GHz · 39.5 TFLOPS FP16 · 150 GB/s", 94),
    ("zh/cover_part2", "Apple M6 神经网络引擎（ANE）解析 · 中篇", "内部微架构", "片上缓存", "与双引擎切分", "TD v24 · Q15.16 累加器 · 2 MiB L2 · 64 KiB/NE", 94),
    ("zh/cover_part2_alt", "Apple M6 Neural Engine · 内部架构、片上缓存与双引擎切分", "Apple M6", "神经网络引擎", "解析 · 中篇", "TD v24 · Q15.16 累加器 · 2 MiB L2 · 64 KiB/NE", 94),
    ("zh/cover_part3", "Apple M6 神经网络引擎（ANE）解析 · 下篇", "主机调度", "动态调频", "与真实功耗", "77% 忙碌比例 · 0.58 pJ/MAC · 6.2 / 10.8 W", 94),
    ("zh/cover_part3_alt", "Apple M6 Neural Engine · 主机调度、动态调频与功耗", "Apple M6", "神经网络引擎", "解析 · 下篇", "77% 忙碌比例 · 0.58 pJ/MAC · 6.2 / 10.8 W", 94),
    # English covers
    ("en/cover_part1", "Apple M6 Neural Engine · Part 1", "Compute,", "Bandwidth &", "Workloads.", "32 NEs · 2.58 GHz · 39.5 TFLOPS FP16 · 150 GB/s", 88),
    ("en/cover_part2", "Apple M6 Neural Engine · Part 2", "Datapath,", "2 MiB L2 &", "Dual Split.", "TD v24 · Q15.16 Accumulator · 64 KiB/NE", 88),
    ("en/cover_part3", "Apple M6 Neural Engine · Part 3", "Scheduling,", "CLPC Clock", "& Power.", "77% Busy Target · 0.58 pJ/MAC · 6.2 / 10.8 W", 88),
]

for rel, kicker, l1, l2, l3, sub, fs in VARIANTS:
    out_png = ROOT / "substack" / f"{rel}.png"
    out_png.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as tf:
        tf.write(build_html(kicker, l1, l2, l3, sub, fs))
        tmp_html = Path(tf.name)
    try:
        subprocess.run(
            [
                CHROME,
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--force-device-scale-factor=2",
                "--window-size=1200,672",
                "--allow-file-access-from-files",
                f"--screenshot={out_png}",
                f"file://{tmp_html}",
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        print(f"Rendered {out_png}")
    finally:
        tmp_html.unlink(missing_ok=True)
