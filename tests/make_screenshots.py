# -*- coding: utf-8 -*-
"""生成真实运行截图: 一张 demo 输出, 一张 unittest 结果."""
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

FONT_PATH = "C:/Windows/Fonts/msyh.ttc"
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
SHOTS = os.path.join(ROOT, "screenshots")
PY = sys.executable

TITLE = "retry-circuit | 弹性执行: 重试 + 退避 + 熔断"
MODULE = "retry_circuit"
DEMO_CMD = [PY, "-c",
            "import sys; sys.path.insert(0, r'%s'); import %s; print(%s.demo())"
            % (os.path.join(ROOT, "src"), MODULE, MODULE)]
TEST_CMD = [PY, "-m", "unittest", "discover", "-s", "tests"]


def wrap(text, font, max_width, draw):
    lines = []
    for raw in text.split("\n"):
        if not raw:
            lines.append("")
            continue
        cur = ""
        for ch in raw:
            trial = cur + ch
            if draw.textlength(trial, font=font) <= max_width:
                cur = trial
            else:
                lines.append(cur)
                cur = ch
        lines.append(cur)
    return lines


def render(path, heading, body):
    font_title = ImageFont.truetype(FONT_PATH, 30)
    font_head = ImageFont.truetype(FONT_PATH, 22)
    font_body = ImageFont.truetype(FONT_PATH, 17)
    pad = 36
    W = 1080
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    lines = wrap(body, font_body, W - 2 * pad, probe)
    line_h = 26
    H = pad * 2 + 60 + 40 + len(lines) * line_h + 20
    img = Image.new("RGB", (W, H), (18, 22, 30))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 6], fill=(60, 130, 246))
    d.text((pad, 34), TITLE, font=font_title, fill=(230, 236, 245))
    d.text((pad, 92), heading, font=font_head, fill=(120, 200, 160))
    y = 150
    for ln in lines:
        color = (200, 214, 232)
        if "[BLOCK]" in ln or "FAILURE" in ln or "REJECTED" in ln or "FAIL" in ln:
            color = (240, 130, 130)
        elif "[SUCCESS" in ln or "OK" in ln or "Ran " in ln or "SUCCESS" in ln:
            color = (130, 220, 150)
        elif ln.startswith("---"):
            color = (120, 180, 240)
        d.text((pad, y), ln, font=font_body, fill=color)
        y += line_h
    img.save(path)
    print("saved:", path, "size:", img.size)


def run(cmd):
    p = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    return p.stdout


def main():
    os.makedirs(SHOTS, exist_ok=True)
    demo_out = run(DEMO_CMD)
    render(os.path.join(SHOTS, "01-demo-output.png"), "运行输出: 5 组场景 (重试/永久故障/熔断/恢复)", demo_out)
    test_out = run(TEST_CMD)
    render(os.path.join(SHOTS, "02-test-result.png"), "测试结果: python -m unittest discover -s tests", test_out)
    print("DONE")


if __name__ == "__main__":
    main()
