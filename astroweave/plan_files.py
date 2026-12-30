"""Read observation steps from plain text and Word document bodies."""

from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

MAX_CONTENT = 1024 * 1024
MAX_STEPS = 1000
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def read_document(path):
    path = Path(path)
    if path.suffix.casefold() == ".docx":
        return read_word(path)
    with path.open("rb") as stream:
        data = stream.read(MAX_CONTENT + 1)
    if len(data) > MAX_CONTENT:
        raise ValueError("计划文件内容超过 1 MiB")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("请将计划文本保存为 UTF-8 编码") from error


def paragraph_text(paragraph):
    fragments = []
    for node in paragraph.iter():
        if node.tag == WORD + "t":
            fragments.append(node.text or "")
        elif node.tag == WORD + "tab":
            fragments.append(" ")
        elif node.tag in (WORD + "br", WORD + "cr"):
            fragments.append("\n")
    return "".join(fragments)


def read_word(path):
    try:
        with ZipFile(path) as package:
            document = package.getinfo("word/document.xml")
            if document.file_size > MAX_CONTENT:
                raise ValueError("Word 计划正文超过 1 MiB")
            xml = package.read(document)
    except (BadZipFile, CompressionError, KeyError, RuntimeError, NotImplementedError) as error:
        raise ValueError("无法读取 Word 正文，请使用未加密的 .docx 文件") from error
    declarations = xml.replace(b"\0", b"").upper()
    if b"<!DOCTYPE" in declarations or b"<!ENTITY" in declarations:
        raise ValueError("Word 正文包含不支持的 XML 声明")
    try:
        body = ElementTree.fromstring(xml).find(WORD + "body")
    except (ElementTree.ParseError, LookupError) as error:
        raise ValueError("Word 计划正文格式无效") from error
    if body is None:
        raise ValueError("Word 计划缺少正文")
    lines = []
    for block in body:
        if block.tag == WORD + "p":
            lines.append(paragraph_text(block))
        elif block.tag == WORD + "tbl":
            for row in block.findall(WORD + "tr"):
                cells = row.findall(WORD + "tc")
                if any(child.tag not in (WORD + "p", WORD + "tcPr") for cell in cells for child in cell):
                    raise ValueError("Word 计划表格请使用普通文本单元格")
                lines.append(" ".join(" ".join(paragraph_text(p) for p in cell.findall(WORD + "p"))
                                      for cell in cells))
        elif block.tag != WORD + "sectPr":
            raise ValueError("请将计划步骤写在 Word 正文段落或单层表格中")
    return "\n".join(lines)
