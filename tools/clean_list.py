import os
import re

SPEAKER_NAME = "nene"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LIST_FILE = os.path.join(BASE_DIR, f"{SPEAKER_NAME}.list")
FAILED_DIR = os.path.join(BASE_DIR, "failed")


def is_hallucination(text: str) -> tuple[bool, str]:
    """检测 Whisper 识别幻觉。返回 (是否异常, 原因)。"""
    text = text.strip()
    if not text:
        return True, "空文本"

    cleaned = re.sub(r"[、。,.\s!?！？]", "", text)
    if not cleaned:
        return True, "仅含标点"

    if len(cleaned) >= 20 and len(set(cleaned)) <= 2:
        return True, f"字符极少({len(set(cleaned))}种)"

    if len(cleaned) >= 30:
        for n in range(2, 9):
            for start in range(min(20, len(cleaned) - n)):
                pat = cleaned[start:start + n]
                repeats = cleaned.count(pat)
                if repeats * n >= len(cleaned) * 0.7 and repeats >= 5:
                    return True, f"{n}-gram '{pat}' 重复 {repeats} 次"

    if len(text) >= 40:
        for n in (1, 2, 3):
            for start in range(min(10, len(text) - n * 5)):
                pat = text[start:start + n]
                run = 1
                i = start + n
                while i + n <= len(text) and text[i:i + n] == pat:
                    run += 1
                    i += n
                if run >= 8:
                    return True, f"连续重复 '{pat}' x{run}"

    return False, ""


def main():
    if not os.path.exists(LIST_FILE):
        print(f"未找到 {LIST_FILE}")
        return

    os.makedirs(FAILED_DIR, exist_ok=True)

    with open(LIST_FILE, "r", encoding="utf-8") as f:
        lines = [ln.rstrip("\n") for ln in f if ln.strip()]

    keep, removed = [], []
    for line in lines:
        parts = line.split("|", 3)
        if len(parts) != 4:
            keep.append(line)
            continue

        rel_path, _, _, text = parts
        bad, reason = is_hallucination(text)

        if bad:
            filename = os.path.basename(rel_path)
            src = os.path.join(BASE_DIR, filename)
            dest = os.path.join(FAILED_DIR, filename)
            moved = False
            if os.path.exists(src):
                os.rename(src, dest)
                moved = True
            removed.append((filename, reason, moved))
            print(f"[剔除] {filename}  ({reason}){'  [文件已移动]' if moved else '  [源文件不存在]'}")
        else:
            keep.append(line)

    with open(LIST_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(keep) + "\n")

    print(f"\n完成：保留 {len(keep)} 条，剔除 {len(removed)} 条")


if __name__ == "__main__":
    main()
