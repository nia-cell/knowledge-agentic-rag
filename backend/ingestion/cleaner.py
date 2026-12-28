"""清除空白和非法控制字符，保留段落、标题、型号及表格。"""
import re


def clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()
