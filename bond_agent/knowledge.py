"""Separate structured imports and local lexical document retrieval."""
from copy import deepcopy
from csv import DictReader
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from bond_pricing.demo import ROOT
from bond_pricing.schema import Evidence, InputError, integer, mapping, string

MAX_FILE_BYTES = 5 * 1024 * 1024
CSV_SECTIONS = ("comparables", "benchmarks", "credit_spreads", "financials")
NUMERIC_COLUMNS = {"term_years", "issue_yield_pct", "issue_amount", "yield_pct", "spread_bp"}
JSON_COLUMNS = {"evidence", "figures", "options", "enhancements", "is_innovation"}
TOKEN = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9]+")


def decode_text(blob):
    if not isinstance(blob, bytes) or len(blob) > MAX_FILE_BYTES:
        raise InputError("本地文件超过 5 MiB 限制或格式不正确")
    try:
        return blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InputError("文本文件必须使用 UTF-8") from None


def load_json(text):
    def unique_pairs(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise InputError("JSON 包含重复字段")
        return result

    def reject_constant(_):
        raise InputError("JSON 不支持非有限数值")

    try:
        return json.loads(text, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
    except (json.JSONDecodeError, TypeError, RecursionError):
        raise InputError("JSON 格式不正确") from None


def import_case(blob):
    return mapping(load_json(decode_text(blob)), "case")


def add_csv_rows(case, section, blob):
    section = string(section, "section", CSV_SECTIONS)
    reader = DictReader(StringIO(decode_text(blob)))
    headers = reader.fieldnames or []
    if not headers or len(set(headers)) != len(headers) or any(not h or h != h.strip() for h in headers):
        raise InputError("CSV 表头为空、重复或边界含空格")
    indexed = []
    for index, raw in enumerate(reader, start=2):
        if len(indexed) >= 2000 or None in raw or any(v is None for v in raw.values()):
            raise InputError(f"CSV 第 {index} 行列数有误或超过行数限制")
        item = {}
        for key, value in raw.items():
            value = value.strip()
            if value == "":
                item[key] = None
            elif key in NUMERIC_COLUMNS or key in JSON_COLUMNS:
                item[key] = load_json(value)
            else:
                item[key] = value
        indexed.append(item)
    result = deepcopy(case)
    existing = result.get(section, [])
    if not isinstance(existing, list):
        raise InputError("案例表必须为列表")
    result[section] = [*existing, *indexed]
    return result


def tokens(text):
    words = set()
    for value in TOKEN.findall(text.casefold()):
        if value.isascii() or len(value) == 1:
            words.add(value)
        else:
            words.update(a + b for a, b in zip(value, value[1:]))
    return words


def passages_from_file(name, blob):
    suffix = Path(name).suffix.lower()
    if not isinstance(blob, bytes) or len(blob) > MAX_FILE_BYTES:
        raise InputError("研究材料超过 5 MiB 限制")
    if suffix in {".md", ".txt"}:
        return [(f"第 {i} 行", line) for i, line in enumerate(decode_text(blob).splitlines(), start=1) if line.strip()]
    if suffix == ".docx":
        try:
            with ZipFile(BytesIO(blob)) as document:
                member = document.getinfo("word/document.xml")
                if member.file_size > MAX_FILE_BYTES:
                    raise InputError("DOCX 正文解压后超过大小限制")
                root = ElementTree.fromstring(document.read(member))
        except (BadZipFile, KeyError, ElementTree.ParseError):
            raise InputError("无法读取 DOCX 正文") from None
        namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        return [
            (f"第 {i} 段", "".join(t.text or "" for t in para.iter(f"{namespace}t")))
            for i, para in enumerate(root.iter(f"{namespace}p"), start=1)
        ]
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise InputError("读取 PDF 需安装可选依赖 pypdf") from None
        try:
            pdf = PdfReader(BytesIO(blob))
            if pdf.is_encrypted or len(pdf.pages) > 150:
                raise InputError("PDF 不可加密且最多 150 页")
            return [(f"第 {i} 页", page.extract_text() or "") for i, page in enumerate(pdf.pages, start=1)]
        except InputError:
            raise
        except Exception:
            raise InputError("无法提取 PDF 文本") from None
    raise InputError("知识材料仅支持 Markdown、TXT、DOCX 和文本 PDF")


class KnowledgeBase:
    def __init__(self, as_of, data_type):
        self.as_of = as_of
        self.data_type = data_type
        self.index = []

    def _index(self, name, blob, evidence):
        source_name = Path(name).name
        for position, text in passages_from_file(source_name, blob):
            for start in range(0, min(len(text), 12000), 600):
                excerpt = text[start:start + 600].strip()
                if excerpt:
                    citation = {
                        **evidence, "source": source_name,
                        "position": position if start == 0 else f"{position} · 字符 {start + 1} 起",
                        "material_reference": evidence["position"],
                    }
                    self.index.append((tokens(excerpt), excerpt, citation))

    @classmethod
    def for_case(cls, engine):
        library = cls(engine.as_of, engine.data_type)
        for path in (ROOT / "AGENTS.md", ROOT / "科创债发行定价 AI Agent 说明文档.docx"):
            if path.is_file():
                library._index(path.name, path.read_bytes(), {
                    "data_type": "reference", "published_on": None, "period_end": None, "position": "项目业务资料",
                })
        return library

    def add_document(self, name, blob, evidence):
        evidence = Evidence.parse(evidence, self.as_of, self.data_type, "document.evidence")
        self._index(string(name, "name"), blob, evidence.view())

    def search(self, query, limit=4):
        query = string(query, "query")
        limit = integer(limit, "limit", 1, 10)
        wanted = tokens(query)
        hits = []
        if wanted:
            for index, (words, passage, citation) in enumerate(self.index):
                if overlap := len(wanted.intersection(words)):
                    score = overlap / len(wanted)
                    if query.casefold() in passage.casefold():
                        score += 1
                    hits.append((score, index, passage, citation))
        hits.sort(key=lambda hit: (-hit[0], hit[1]))
        return {
            "method": "lexical_keyword_overlap", "query": query,
            "hits": [{"score": score, "excerpt": text, "citation": citation} for score, _, text, citation in hits[:limit]],
        }
