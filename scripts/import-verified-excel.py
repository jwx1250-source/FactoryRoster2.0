#!/usr/bin/env python3
"""将本地核验 Excel 供应商数据规范化导入 FactoryRoster 2.0（Supabase）。

特性：
- 仅使用 Python 3 标准库，无需安装第三方包。
- 默认开启 DRY-RUN 模式（不写数据库），需显式传入 --apply 才执行写入。
- 自动识别两种本地表格格式：contact-master（联系方式总表）与 verified-sheet（已核验工作簿）。
- 完整内置 10 大行业 + 68 组二级类目编码映射，严格满足 2.0 全部 CHECK 约束与触发器。
- 支持 --compare-with 跨表重合度与互补字段分析，默认脱敏预览，绝不打印密钥明文。
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

PRIMARY_INDUSTRY_ID_TO_SLUG: dict[str, str] = {
    "1": "consumer-electronics",
    "2": "led-lighting",
    "3": "packaging-and-printing",
    "4": "plastic-products",
    "5": "furniture-and-home",
    "6": "beauty-and-personal-care",
    "7": "kitchenware",
    "8": "pet-products",
    "9": "apparel-and-textiles",
    "10": "sports-and-outdoor",
}

INDUSTRY_NAME_TO_SLUG: dict[str, str] = {
    "consumer electronics": "consumer-electronics",
    "electronics": "consumer-electronics",
    "led lighting": "led-lighting",
    "lighting": "led-lighting",
    "packaging & printing": "packaging-and-printing",
    "packaging and printing": "packaging-and-printing",
    "packaging": "packaging-and-printing",
    "plastic products": "plastic-products",
    "plastic": "plastic-products",
    "furniture & home": "furniture-and-home",
    "furniture and home": "furniture-and-home",
    "furniture": "furniture-and-home",
    "beauty & personal care": "beauty-and-personal-care",
    "beauty and personal care": "beauty-and-personal-care",
    "kitchenware": "kitchenware",
    "pet products": "pet-products",
    "apparel & textiles": "apparel-and-textiles",
    "apparel and textiles": "apparel-and-textiles",
    "sports & outdoor": "sports-and-outdoor",
    "sports and outdoor": "sports-and-outdoor",
}

# 已核验.xlsx 全部 68 组 (industry_id, secondary_category_id) -> 2.0 二级类目 slug
# 注：(4, 302) 修正为 plastic-products-plastic-packaging 以满足父子行业一致触发器
SECONDARY_CATEGORY_CODE_MAP: dict[tuple[str, str], str] = {
    # 1 Consumer Electronics
    ("1", "101"): "consumer-electronics-audio-devices",
    ("1", "102"): "consumer-electronics-chargers-and-cables",
    ("1", "103"): "consumer-electronics-computer-accessories",
    ("1", "104"): "consumer-electronics-phone-accessories",
    ("1", "105"): "consumer-electronics-security-cameras",
    ("1", "106"): "consumer-electronics-smart-home-devices",
    ("1", "107"): "consumer-electronics-wearables",
    # 2 LED Lighting
    ("2", "201"): "led-lighting-commercial-lighting",
    ("2", "202"): "led-lighting-led-bulbs",
    ("2", "203"): "led-lighting-led-panel-lights",
    ("2", "204"): "led-lighting-led-strip-lights",
    ("2", "205"): "led-lighting-outdoor-lighting",
    ("2", "206"): "led-lighting-smart-lighting",
    ("2", "207"): "led-lighting-solar-lights",
    # 3 Packaging & Printing
    ("3", "301"): "packaging-and-printing-cosmetic-packaging",
    ("3", "302"): "packaging-and-printing-flexible-packaging",
    ("3", "303"): "packaging-and-printing-food-packaging",
    ("3", "304"): "packaging-and-printing-labels-and-stickers",
    ("3", "305"): "packaging-and-printing-mailer-boxes",
    ("3", "306"): "packaging-and-printing-paper-boxes",
    ("3", "307"): "packaging-and-printing-plastic-bottles",
    ("3", "308"): "packaging-and-printing-rigid-boxes",
    # 4 Plastic Products
    ("4", "302"): "plastic-products-plastic-packaging",
    ("4", "403"): "plastic-products-plastic-containers",
    ("4", "404"): "plastic-products-plastic-household-products",
    ("4", "405"): "plastic-products-plastic-packaging",
    ("4", "406"): "plastic-products-storage-products",
    # 5 Furniture & Home
    ("5", "503"): "furniture-and-home-home-decor",
    ("5", "504"): "furniture-and-home-home-furniture",
    ("5", "505"): "furniture-and-home-home-storage",
    ("5", "506"): "furniture-and-home-office-furniture",
    ("5", "507"): "furniture-and-home-outdoor-furniture",
    # 6 Beauty & Personal Care
    ("6", "601"): "beauty-and-personal-care-beauty-tools",
    ("6", "602"): "beauty-and-personal-care-hair-tools",
    ("6", "603"): "beauty-and-personal-care-makeup-brushes",
    ("6", "604"): "beauty-and-personal-care-nail-products",
    ("6", "605"): "beauty-and-personal-care-perfume-bottles",
    ("6", "606"): "beauty-and-personal-care-personal-care-devices",
    ("6", "607"): "beauty-and-personal-care-skincare-containers",
    # 7 Kitchenware
    ("7", "701"): "kitchenware-coffee-accessories",
    ("7", "702"): "kitchenware-cookware",
    ("7", "703"): "kitchenware-drinkware",
    ("7", "704"): "kitchenware-kitchen-storage",
    ("7", "705"): "kitchenware-kitchen-tools",
    ("7", "706"): "kitchenware-small-kitchen-appliances",
    ("7", "707"): "kitchenware-tableware",
    # 8 Pet Products
    ("8", "801"): "pet-products-cat-products",
    ("8", "802"): "pet-products-dog-products",
    ("8", "803"): "pet-products-pet-beds",
    ("8", "804"): "pet-products-pet-collars-and-leashes",
    ("8", "805"): "pet-products-pet-feeding-products",
    ("8", "806"): "pet-products-pet-grooming-products",
    ("8", "807"): "pet-products-pet-toys",
    # 9 Apparel & Textiles
    ("9", "901"): "apparel-and-textiles-activewear",
    ("9", "902"): "apparel-and-textiles-bags",
    ("9", "903"): "apparel-and-textiles-children-clothing",
    ("9", "904"): "apparel-and-textiles-fabrics",
    ("9", "905"): "apparel-and-textiles-home-textiles",
    ("9", "906"): "apparel-and-textiles-socks",
    ("9", "907"): "apparel-and-textiles-t-shirts",
    ("9", "908"): "apparel-and-textiles-underwear",
    # 10 Sports & Outdoor
    ("10", "1001"): "sports-and-outdoor-bicycle-accessories",
    ("10", "1002"): "sports-and-outdoor-camping-gear",
    ("10", "1003"): "sports-and-outdoor-fitness-equipment",
    ("10", "1004"): "sports-and-outdoor-outdoor-products",
    ("10", "1005"): "sports-and-outdoor-sports-goods",
    ("10", "1006"): "sports-and-outdoor-water-sports-products",
    ("10", "1007"): "sports-and-outdoor-yoga-products",
}

# 用于联系方式总表按主营产品推断二级类目
SECONDARY_KEYWORD_RULES: dict[str, list[tuple[str, tuple[str, ...]]]] = {
    "consumer-electronics": [
        ("consumer-electronics-chargers-and-cables", ("charger", "charging", "cable", "usb", "wire harness", "adapter", "power cord")),
        ("consumer-electronics-audio-devices", ("earphone", "headphone", "speaker", "audio", "tws", "microphone", "bluetooth")),
        ("consumer-electronics-security-cameras", ("camera", "cctv", "surveillance", "video doorbell", "nvr")),
        ("consumer-electronics-smart-home-devices", ("smart plug", "smart switch", "smart lock", "smart home", "sensor", "switch", "keypad")),
        ("consumer-electronics-computer-accessories", ("keyboard", "mouse", "laptop", "webcam", "hub", "monitor")),
        ("consumer-electronics-wearables", ("smart watch", "smartwatch", "fitness tracker", "wearable", "band")),
        ("consumer-electronics-phone-accessories", ("phone", "screen protector", "mobile", "case")),
    ],
    "led-lighting": [
        ("led-lighting-solar-lights", ("solar",)),
        ("led-lighting-led-strip-lights", ("strip", "tape", "neon", "ribbon")),
        ("led-lighting-led-panel-lights", ("panel", "ceiling", "recessed", "downlight", "tube")),
        ("led-lighting-led-bulbs", ("bulb", "e27", "gu10", "filament", "lamp")),
        ("led-lighting-smart-lighting", ("smart light", "smart bulb", "wifi light", "app-controlled")),
        ("led-lighting-outdoor-lighting", ("street", "flood", "stadium", "tunnel", "garden", "landscape", "christmas", "outdoor", "wall pack", "high bay")),
        ("led-lighting-commercial-lighting", ("track", "linear", "pendant", "shop", "commercial")),
    ],
    "packaging-and-printing": [
        ("packaging-and-printing-cosmetic-packaging", ("cosmetic", "skincare", "makeup", "perfume", "lipstick", "cream jar", "airless")),
        ("packaging-and-printing-food-packaging", ("food", "coffee", "tea bag", "bakery", "takeaway", "foil tray", "cup")),
        ("packaging-and-printing-labels-and-stickers", ("label", "sticker", "decal", "adhesive", "barcode", "thermal")),
        ("packaging-and-printing-flexible-packaging", ("flexible", "pouch", "stand-up", "spout", "zip-lock", "sachet", "bag", "film")),
        ("packaging-and-printing-mailer-boxes", ("mailer", "shipping box", "tuck side", "corrugated", "subscription")),
        ("packaging-and-printing-rigid-boxes", ("rigid box", "magnetic box", "luxury box", "gift box", "hard box")),
        ("packaging-and-printing-plastic-bottles", ("bottle", "jar", "pump", "spray", "dropper")),
        ("packaging-and-printing-paper-boxes", ("paper box", "cardboard", "kraft", "carton", "folding", "box", "print")),
    ],
    "plastic-products": [
        ("plastic-products-plastic-bottles", ("bottle", "jar", "flask")),
        ("plastic-products-plastic-packaging", ("packaging", "bag", "film", "wrap", "pouch", "shrink", "blister")),
        ("plastic-products-storage-products", ("storage", "organizer", "rack", "bin", "shelv")),
        ("plastic-products-plastic-containers", ("container", "crate", "bucket", "tray", "tank")),
        ("plastic-products-injection-molded-parts", ("injection", "molded", "moulded", "mold", "mould", "component")),
        ("plastic-products-custom-plastic-parts", ("custom plastic", "cnc", "extrusion", "part")),
        ("plastic-products-plastic-household-products", ("household", "hanger", "dustpan", "waste", "kitchen", "cup")),
    ],
    "furniture-and-home": [
        ("furniture-and-home-office-furniture", ("office", "desk", "ergonomic", "workstation", "conference", "filing", "laboratory")),
        ("furniture-and-home-outdoor-furniture", ("outdoor", "patio", "rattan", "garden furniture")),
        ("furniture-and-home-home-storage", ("storage", "closet", "wardrobe", "shoe rack", "cabinet")),
        ("furniture-and-home-bathroom-accessories", ("bathroom", "shower", "towel rack", "soap")),
        ("furniture-and-home-garden-products", ("garden", "planter", "pot", "lawn")),
        ("furniture-and-home-home-decor", ("decor", "wall", "pillow", "mirror", "vase", "artificial", "ornament")),
        ("furniture-and-home-home-furniture", ("sofa", "bed", "table", "chair", "bookshelf", "furniture")),
    ],
    "beauty-and-personal-care": [
        ("beauty-and-personal-care-makeup-brushes", ("brush",)),
        ("beauty-and-personal-care-nail-products", ("nail", "gel polish", "uv lamp")),
        ("beauty-and-personal-care-perfume-bottles", ("perfume", "fragrance")),
        ("beauty-and-personal-care-skincare-containers", ("jar", "serum", "airless", "lotion", "skincare")),
        ("beauty-and-personal-care-hair-tools", ("hair", "dryer", "straightener", "curling")),
        ("beauty-and-personal-care-personal-care-devices", ("toothbrush", "flosser", "shaver", "epilator")),
        ("beauty-and-personal-care-beauty-tools", ("beauty", "massager", "led mask")),
    ],
    "kitchenware": [
        ("kitchenware-coffee-accessories", ("coffee", "french press", "grinder", "frother", "espresso")),
        ("kitchenware-cookware", ("pan", "pot", "wok", "cookware", "saucepan")),
        ("kitchenware-drinkware", ("bottle", "mug", "thermos", "tumbler", "flask", "cup")),
        ("kitchenware-kitchen-storage", ("canister", "spice rack", "organizer", "food storage")),
        ("kitchenware-small-kitchen-appliances", ("kettle", "air fryer", "blender", "rice cooker", "toaster")),
        ("kitchenware-tableware", ("plate", "cutlery", "bowl", "glassware", "dinnerware")),
        ("kitchenware-kitchen-tools", ("knife", "knives", "cutting board", "peeler", "utensil")),
    ],
    "pet-products": [
        ("pet-products-pet-beds", ("bed", "cushion", "mat", "house")),
        ("pet-products-pet-collars-and-leashes", ("collar", "leash", "harness")),
        ("pet-products-pet-feeding-products", ("bowl", "feeder", "fountain", "feeding")),
        ("pet-products-pet-grooming-products", ("clipper", "grooming", "brush", "shampoo")),
        ("pet-products-pet-toys", ("toy", "chew")),
        ("pet-products-cat-products", ("cat", "litter", "scratch")),
        ("pet-products-dog-products", ("dog", "pet")),
    ],
    "apparel-and-textiles": [
        ("apparel-and-textiles-activewear", ("activewear", "yoga", "legging", "sports bra", "gym")),
        ("apparel-and-textiles-bags", ("bag", "backpack", "handbag", "tote")),
        ("apparel-and-textiles-children-clothing", ("kid", "baby", "children", "romper")),
        ("apparel-and-textiles-fabrics", ("fabric", "textile", "cotton", "polyester", "silk", "linen")),
        ("apparel-and-textiles-home-textiles", ("bedding", "curtain", "towel", "pillowcase", "blanket")),
        ("apparel-and-textiles-socks", ("sock",)),
        ("apparel-and-textiles-t-shirts", ("t-shirt", "tee", "shirt")),
        ("apparel-and-textiles-underwear", ("underwear", "brief", "boxer", "bralette", "lingerie")),
    ],
    "sports-and-outdoor": [
        ("sports-and-outdoor-bicycle-accessories", ("bike", "bicycle", "cycling", "helmet")),
        ("sports-and-outdoor-camping-gear", ("tent", "sleeping bag", "camping", "lantern", "stove")),
        ("sports-and-outdoor-yoga-products", ("yoga",)),
        ("sports-and-outdoor-water-sports-products", ("swim", "surf", "kayak", "goggle", "water")),
        ("sports-and-outdoor-fitness-equipment", ("dumbbell", "treadmill", "fitness", "resistance")),
        ("sports-and-outdoor-outdoor-products", ("trekking", "hiking", "outdoor", "backpack")),
        ("sports-and-outdoor-sports-goods", ("ball", "racket", "sport")),
    ],
}

# 用于总表行业列为空时按产品/公司名推断一级行业
PRIMARY_INFER_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("packaging-and-printing", ("packaging", "box", "carton", "label", "sticker", "pouch", "printing", "包装", "纸箱", "标签", "彩盒", "印务", "印刷")),
    ("led-lighting", ("led ", "lighting", "lamp", "bulb", "flood light", "street light", "照明", "灯具", "光电")),
    ("pet-products", ("pet ", "dog collar", "cat tree", "宠物")),
    ("furniture-and-home", ("furniture", "sofa", "desk", "chair", "cabinet", "wardrobe", "家具", "家居")),
    ("consumer-electronics", ("cable", "wire harness", "charger", "earphone", "bluetooth", "camera", "sensor", "switch", "electronic", "电子", "线缆", "传感器")),
    ("plastic-products", ("injection mould", "injection mold", "plastic", "pvc", "abs", "pp ", "pet bottle", "塑料", "塑胶", "注塑")),
    ("kitchenware", ("cookware", "kitchen", "mug", "thermos", "cutlery", "blender", "厨具", "餐具")),
    ("beauty-and-personal-care", ("cosmetic", "makeup", "nail", "perfume", "hair dryer", "skincare", "美容", "化妆")),
    ("apparel-and-textiles", ("apparel", "garment", "clothing", "fabric", "textile", "socks", "underwear", "服装", "纺织")),
    ("sports-and-outdoor", ("fitness", "yoga", "camping", "bicycle", "swimwear", "sport", "运动", "户外")),
]

# 仅在 --infer-location 显式开启时从地址或英文公司名前缀推断省市
CITY_TO_PROVINCE: dict[str, tuple[str, str]] = {
    "shenzhen": ("Guangdong", "Shenzhen"),
    "guangzhou": ("Guangdong", "Guangzhou"),
    "dongguan": ("Guangdong", "Dongguan"),
    "foshan": ("Guangdong", "Foshan"),
    "zhongshan": ("Guangdong", "Zhongshan"),
    "huizhou": ("Guangdong", "Huizhou"),
    "zhuhai": ("Guangdong", "Zhuhai"),
    "shantou": ("Guangdong", "Shantou"),
    "jiangmen": ("Guangdong", "Jiangmen"),
    "chaozhou": ("Guangdong", "Chaozhou"),
    "jieyang": ("Guangdong", "Jieyang"),
    "zhaoqing": ("Guangdong", "Zhaoqing"),
    "ningbo": ("Zhejiang", "Ningbo"),
    "hangzhou": ("Zhejiang", "Hangzhou"),
    "wenzhou": ("Zhejiang", "Wenzhou"),
    "yiwu": ("Zhejiang", "Yiwu"),
    "jiaxing": ("Zhejiang", "Jiaxing"),
    "shaoxing": ("Zhejiang", "Shaoxing"),
    "taizhou": ("Zhejiang", "Taizhou"),
    "jinhua": ("Zhejiang", "Jinhua"),
    "huzhou": ("Zhejiang", "Huzhou"),
    "suzhou": ("Jiangsu", "Suzhou"),
    "wuxi": ("Jiangsu", "Wuxi"),
    "nanjing": ("Jiangsu", "Nanjing"),
    "changzhou": ("Jiangsu", "Changzhou"),
    "nantong": ("Jiangsu", "Nantong"),
    "yangzhou": ("Jiangsu", "Yangzhou"),
    "xuzhou": ("Jiangsu", "Xuzhou"),
    "xiamen": ("Fujian", "Xiamen"),
    "quanzhou": ("Fujian", "Quanzhou"),
    "fuzhou": ("Fujian", "Fuzhou"),
    "zhangzhou": ("Fujian", "Zhangzhou"),
    "putian": ("Fujian", "Putian"),
    "qingdao": ("Shandong", "Qingdao"),
    "jinan": ("Shandong", "Jinan"),
    "yantai": ("Shandong", "Yantai"),
    "linyi": ("Shandong", "Linyi"),
    "weifang": ("Shandong", "Weifang"),
    "weihai": ("Shandong", "Weihai"),
    "shanghai": ("Shanghai", "Shanghai"),
    "beijing": ("Beijing", "Beijing"),
    "tianjin": ("Tianjin", "Tianjin"),
    "chongqing": ("Chongqing", "Chongqing"),
    "chengdu": ("Sichuan", "Chengdu"),
    "wuhan": ("Hubei", "Wuhan"),
    "changsha": ("Hunan", "Changsha"),
    "hefei": ("Anhui", "Hefei"),
    "zhengzhou": ("Henan", "Zhengzhou"),
    "shijiazhuang": ("Hebei", "Shijiazhuang"),
    "cangzhou": ("Hebei", "Cangzhou"),
    "baoding": ("Hebei", "Baoding"),
    "langfang": ("Hebei", "Langfang"),
    "nanchang": ("Jiangxi", "Nanchang"),
    "nanning": ("Guangxi", "Nanning"),
    "kunming": ("Yunnan", "Kunming"),
    "xi'an": ("Shaanxi", "Xi'an"),
    "xian": ("Shaanxi", "Xi'an"),
}

PLACEHOLDER_CN_NAME_RE = re.compile(
    r"^(?:[\u4e00-\u9fff]{2,4}市)?(?:电子|科技|实业|包装|服装|家具|塑料|照明|照明科技|五金|厨具|宠物|运动|用品|运动用品|美容|化妆品|家电|家居|塑胶|日用品|贸易|进出口)有限公司$"
)

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
SPACE_RE = re.compile(r"\s+")
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")

# 与 2.0 factories_supply_evidence_matches_supplier_type_check 完全一致
DEFAULT_EVIDENCE_BY_SUPPLIER_TYPE: dict[str, str] = {
    "manufacturer": "factory_evidence",
    "authorized_distributor": "authorization_evidence",
    "first_tier_agent": "authorization_evidence",
    "trading_company": "supply_chain_evidence",
    "exporter": "export_evidence",
    "wholesaler": "inventory_evidence",
    "brand_owner": "brand_ownership_evidence",
    "sourcing_service_provider": "service_capability_evidence",
}

ALLOWED_EVIDENCE_BY_SUPPLIER_TYPE: dict[str, set[str]] = {
    "manufacturer": {"factory_evidence"},
    "authorized_distributor": {"authorization_evidence"},
    "first_tier_agent": {"authorization_evidence", "supplier_relationship_evidence"},
    "trading_company": {"supply_chain_evidence"},
    "exporter": {"export_evidence"},
    "wholesaler": {"inventory_evidence", "fulfillment_evidence", "showroom_evidence"},
    "brand_owner": {"brand_ownership_evidence"},
    "sourcing_service_provider": {"service_capability_evidence"},
}


def load_dotenv(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    if not os.path.isfile(path):
        return values
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            values[k] = v
    return values


def col_letters_to_index(ref: str) -> int:
    col = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in col:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def list_xlsx_sheets(xlsx_path: str) -> list[tuple[int, str, str]]:
    with zipfile.ZipFile(xlsx_path) as zf:
        wb_xml = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_xml = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rel_map: dict[str, str] = {}
        for rel in rels_xml.findall(f"{{{PKG_REL_NS}}}Relationship"):
            rid = rel.attrib.get("Id", "")
            target = rel.attrib.get("Target", "").lstrip("/")
            if not target.startswith("xl/"):
                target = f"xl/{target}"
            rel_map[rid] = target
        sheets: list[tuple[int, str, str]] = []
        for idx, sh in enumerate(wb_xml.findall(f".//{{{MAIN_NS}}}sheet"), start=1):
            name = sh.attrib.get("name", f"Sheet{idx}")
            rid = sh.attrib.get(f"{{{REL_NS}}}id", "")
            sheets.append((idx, name, rel_map.get(rid, f"xl/worksheets/sheet{idx}.xml")))
        return sheets


def read_xlsx_dicts(xlsx_path: str, target_path: str) -> tuple[list[str], list[dict[str, str]]]:
    with zipfile.ZipFile(xlsx_path) as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst_root.findall(f"{{{MAIN_NS}}}si"):
                shared_strings.append("".join(t.text or "" for t in si.iter(f"{{{MAIN_NS}}}t")))
        sheet_root = ET.fromstring(zf.read(target_path))
        rows: list[dict[int, str]] = []
        max_col = 0
        for row_el in sheet_root.findall(f".//{{{MAIN_NS}}}sheetData/{{{MAIN_NS}}}row"):
            row_map: dict[int, str] = {}
            for cell in row_el.findall(f"{{{MAIN_NS}}}c"):
                ref = cell.attrib.get("r", "")
                cidx = col_letters_to_index(ref) if ref else len(row_map)
                ctype = cell.attrib.get("t", "")
                val = ""
                if ctype == "inlineStr":
                    is_el = cell.find(f"{{{MAIN_NS}}}is")
                    if is_el is not None:
                        val = "".join(t.text or "" for t in is_el.iter(f"{{{MAIN_NS}}}t"))
                else:
                    v_el = cell.find(f"{{{MAIN_NS}}}v")
                    if v_el is not None and v_el.text is not None:
                        if ctype == "s":
                            try:
                                val = shared_strings[int(v_el.text)]
                            except (ValueError, IndexError):
                                val = v_el.text
                        elif ctype == "b":
                            val = "true" if v_el.text == "1" else "false"
                        else:
                            val = v_el.text
                row_map[cidx] = val.strip()
                if cidx + 1 > max_col:
                    max_col = cidx + 1
            if any(row_map.values()):
                rows.append(row_map)
    if not rows:
        return [], []
    headers = [rows[0].get(i, "").strip() for i in range(max_col)]
    records: list[dict[str, str]] = []
    for row_map in rows[1:]:
        d: dict[str, str] = {}
        non_empty = False
        for i, h in enumerate(headers):
            if not h:
                continue
            v = row_map.get(i, "").strip()
            if v:
                non_empty = True
            d[h] = v
        if non_empty:
            records.append(d)
    return headers, records


def resolve_sheet(sheets: list[tuple[int, str, str]], sheet_arg: str | None, forced_fmt: str | None) -> tuple[int, str, str]:
    if sheet_arg:
        if sheet_arg.isdigit():
            target_idx = int(sheet_arg)
            for s in sheets:
                if s[0] == target_idx:
                    return s
            raise ValueError(f"未找到索引为 {target_idx} 的工作表，可用：{[(s[0], s[1]) for s in sheets]}")
        for s in sheets:
            if s[1] == sheet_arg:
                return s
        raise ValueError(f"未找到名称为 '{sheet_arg}' 的工作表，可用：{[(s[0], s[1]) for s in sheets]}")
    preferred = (
        ("全部明细633家", "手机+邮箱齐全") if forced_fmt == "contact-master"
        else ("已核验", "Supplier Records") if forced_fmt == "verified-sheet"
        else ("全部明细633家", "已核验", "手机+邮箱齐全", "Supplier Records")
    )
    for name in preferred:
        for s in sheets:
            if s[1] == name:
                return s
    return sheets[0]


def detect_format(headers: list[str], forced: str | None) -> str:
    if forced:
        return forced
    hs = set(headers)
    if {"中文企业名", "公司英文名", "证据页URL"}.issubset(hs):
        return "contact-master"
    if {"record_id", "company_name", "chinese_name"}.issubset(hs):
        return "verified-sheet"
    raise ValueError(f"无法识别表头格式，请传 --format。前 10 列：{headers[:10]}")


def clean_str(val: str | None) -> str | None:
    if val is None:
        return None
    s = val.strip()
    return s if s else None


def normalize_name_key(name: str | None) -> str:
    if not name:
        return ""
    return " ".join(re.sub(r"[,.]+", " ", name.lower()).split())


def normalize_url(raw: str | None) -> str | None:
    s = clean_str(raw)
    if not s:
        return None
    first = re.split(r"[\s;,]+", s)[0].strip()
    if not first or "." not in first:
        return None
    if not re.match(r"^https?://", first, re.I):
        first = f"https://{first}"
    try:
        parsed = urllib.parse.urlparse(first)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        return None
    if any(ch.isspace() for ch in first):
        return None
    return first


def is_valid_email(raw: str | None) -> bool:
    if not raw:
        return False
    e = raw.strip()
    if not e or SPACE_RE.search(e) or CJK_RE.search(e) or "@" not in e or not EMAIL_RE.match(e):
        return False
    domain = e.split("@", 1)[1]
    return not (domain.startswith(".") or domain.endswith(".") or ".." in domain)


def split_array(raw: str | None) -> list[str]:
    s = clean_str(raw)
    if not s:
        return []
    parts = re.split(r"[,;、|\n]+", s)
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        cleaned = p.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            out.append(cleaned)
    return out


def parse_bool(raw: str | None) -> bool:
    if not raw:
        return False
    return raw.strip().lower() in ("yes", "true", "1", "y", "是")


def parse_year(raw: str | None) -> int | None:
    s = clean_str(raw)
    if not s:
        return None
    m = YEAR_RE.search(s)
    if not m:
        return None
    y = int(m.group(1))
    return y if 1900 <= y <= dt.date.today().year else None


def map_supplier_type(raw: str | None) -> str:
    s = (raw or "").strip().lower()
    if "authorized" in s and "dist" in s:
        return "authorized_distributor"
    if "agent" in s:
        return "first_tier_agent"
    if "trading" in s:
        return "trading_company"
    if "export" in s:
        return "exporter"
    if "wholesale" in s:
        return "wholesaler"
    if "brand" in s:
        return "brand_owner"
    if "sourcing" in s:
        return "sourcing_service_provider"
    return "manufacturer"


def map_supply_evidence_type(supplier_type: str, raw: str | None) -> str:
    s = (raw or "").strip().lower().replace(" ", "_").replace("-", "_")
    allowed = ALLOWED_EVIDENCE_BY_SUPPLIER_TYPE[supplier_type]
    if s in allowed:
        return s
    return DEFAULT_EVIDENCE_BY_SUPPLIER_TYPE[supplier_type]


def map_moq_level(raw: str | None) -> str:
    s = (raw or "").strip().lower()
    if "sample" in s:
        return "sample_supported"
    if "low" in s or "small" in s:
        return "low_moq"
    if "medium" in s or "standard" in s:
        return "standard_moq"
    if "bulk" in s or "high" in s:
        return "bulk_only"
    return "unknown"


def map_supply_model(raw: str | None) -> str:
    s = (raw or "").strip().lower()
    if "authorized" in s or "dist" in s:
        return "authorized_distribution"
    if "agent" in s:
        return "first_tier_agent"
    if "wholesale" in s or "inventory" in s:
        return "wholesale_inventory"
    if "export" in s or "trading" in s:
        return "export_trading"
    if "sourcing" in s:
        return "sourcing_service"
    return "factory_direct"


def is_placeholder_cn_name(name: str | None) -> bool:
    if not name:
        return False
    return bool(PLACEHOLDER_CN_NAME_RE.match(name.strip()))


def infer_location(*texts: str | None) -> tuple[str | None, str | None]:
    combined = " ".join(t for t in texts if t).lower()
    for city_key, (prov, city) in CITY_TO_PROVINCE.items():
        if re.search(rf"\b{re.escape(city_key)}\b", combined):
            return prov, city
    return None, None


def infer_primary_slug(industry_raw: str | None, *texts: str | None) -> str | None:
    if industry_raw:
        mapped = INDUSTRY_NAME_TO_SLUG.get(industry_raw.strip().lower())
        if mapped:
            return mapped
    combined = " ".join(t for t in texts if t).lower()
    for slug, keywords in PRIMARY_INFER_KEYWORDS:
        if any(kw in combined for kw in keywords):
            return slug
    return None


def infer_secondary_slug(primary_slug: str, *texts: str | None) -> str:
    combined = " ".join(t for t in texts if t).lower()
    rules = SECONDARY_KEYWORD_RULES.get(primary_slug, [])
    for sec_slug, keywords in rules:
        if any(kw in combined for kw in keywords):
            return sec_slug
    return rules[-1][0] if rules else primary_slug


def mask_phone(val: str | None) -> str:
    if not val:
        return "-"
    digits = re.sub(r"\D", "", val)
    return "***" if len(digits) <= 4 else f"{digits[:3]}****{digits[-2:]}"


def mask_email(val: str | None) -> str:
    if not val or "@" not in val:
        return "-"
    local, domain = val.split("@", 1)
    return f"{local[:2] if len(local) > 2 else local[:1]}***@{domain}"


def build_contact_master_record(
    row: dict[str, str],
    file_name: str,
    sheet_name: str,
    do_infer_location: bool,
) -> tuple[dict[str, Any] | None, str | None]:
    company_en = clean_str(row.get("公司英文名"))
    company_cn = clean_str(row.get("中文企业名"))
    company_name = company_en or company_cn
    if not company_name:
        return None, "missing_company_name"

    industry_raw = clean_str(row.get("行业"))
    main_products_raw = clean_str(row.get("主要产品"))
    primary_slug = infer_primary_slug(industry_raw, main_products_raw, company_en, company_cn)
    if not primary_slug:
        return None, "unmapped_industry"
    secondary_slug = infer_secondary_slug(primary_slug, main_products_raw, company_en, company_cn)

    province = clean_str(row.get("省"))
    city = clean_str(row.get("市"))
    inferred_loc = False
    if (not province or not city) and do_infer_location:
        inf_p, inf_c = infer_location(row.get("公开联系地址"), row.get("注册地址"), company_en)
        province = province or inf_p
        city = city or inf_c
        inferred_loc = bool(province and city)
    if not province or not city:
        return None, "missing_location"

    confidence = (clean_str(row.get("置信度")) or "none").lower()
    address_public = clean_str(row.get("公开联系地址")) or clean_str(row.get("注册地址"))
    mobile = clean_str(row.get("手机"))
    landline = clean_str(row.get("座机"))
    phone = mobile or landline
    email_raw = clean_str(row.get("邮箱"))
    email = email_raw if is_valid_email(email_raw) else None
    evidence_url = normalize_url(row.get("证据页URL"))
    website = normalize_url(row.get("官网"))
    uscc = clean_str(row.get("统一社会信用代码"))
    entity_basis = clean_str(row.get("主体核对依据"))
    ver_method = clean_str(row.get("核验方法"))
    verbatim = clean_str(row.get("逐字引文"))
    notes = clean_str(row.get("备注"))

    source_notes = f"Imported from {file_name} [{sheet_name}] (confidence={confidence})"
    if inferred_loc:
        source_notes += "; location inferred"
    internal_parts = [p for p in [f"USCC: {uscc}" if uscc else None, f"法定代表人: {clean_str(row.get('法定代表人'))}" if clean_str(row.get("法定代表人")) else None, f"注册地址: {clean_str(row.get('注册地址'))}" if clean_str(row.get("注册地址")) else None, f"notes: {notes}" if notes else None] if p]

    factory = {
        "company_name": company_name,
        "chinese_name": company_cn,
        "province": province,
        "city": city,
        "address_public": address_public,
        "main_products": split_array(main_products_raw),
        "website_url": website,
        "supplier_type": "manufacturer",
        "supply_evidence_type": "factory_evidence",
        "moq_level": "unknown",
        "supply_model": "factory_direct",
        "overview": "",
        "is_published": False,
        "is_indexable": False,
        "source_notes": source_notes,
        "internal_notes": " | ".join(internal_parts) if internal_parts else None,
    }

    contact = None
    if phone or email:
        contact = {
            "contact_person": clean_str(row.get("联系人")),
            "position": clean_str(row.get("职务")),
            "verified_phone": phone,
            "verified_email": email,
            "whatsapp": clean_str(row.get("WhatsApp")),
            "wechat": clean_str(row.get("微信")),
            "contact_verification_method": ver_method or "Public source cross-check",
            "is_locked": True,
            "is_active": True,
            "internal_notes": f"source={evidence_url or '-'}; confidence={confidence}; raw_mobile={clean_str(row.get('手机(原文)')) or '-'}; landline={landline or '-'}",
        }

    gov_note = "；".join(p for p in [f"USCC={uscc}" if uscc else None, entity_basis] if p)
    gov_verified = bool((uscc or entity_basis) and clean_str(row.get("注册地址")) and confidence in ("high", "medium"))
    contact_verified = bool((phone or email) and (verbatim or evidence_url) and confidence in ("high", "medium"))

    verifications = [
        {
            "verification_type": "government_registration",
            "status": "verified" if gov_verified else "pending",
            "verification_method": "Public registry / entity cross-check" if gov_verified else None,
            "evidence_note": gov_note[:500] if gov_note else None,
            "evidence_references": [evidence_url] if evidence_url else [],
            "checked_items": {
                "registered_company_name": bool(company_cn and entity_basis),
                "unified_social_credit_code": bool(uscc),
                "business_status": bool(clean_str(row.get("登记状态"))),
                "registered_address": bool(clean_str(row.get("注册地址"))),
            },
        },
        {
            "verification_type": "business_contact",
            "status": "verified" if contact_verified else "pending",
            "verification_method": (ver_method or "Public evidence page cross-check") if contact_verified else None,
            "evidence_note": (verbatim[:500] if verbatim else (f"Evidence URL: {evidence_url}" if evidence_url else None)),
            "evidence_references": [evidence_url] if evidence_url else [],
            "checked_items": {
                "business_phone": bool(phone),
                "business_email": bool(email),
                "contact_person": bool(clean_str(row.get("联系人"))),
                "contact_availability": contact_verified,
            },
        },
        {
            "verification_type": "supply_evidence",
            "status": "pending",
            "verification_method": None,
            "evidence_note": "Awaiting manual supply/factory capability evidence review.",
            "evidence_references": [evidence_url] if evidence_url else [],
            "checked_items": {
                "evidence_source": False,
                "relationship_or_capability": False,
                "evidence_current": False,
            },
        },
    ]

    return {
        "primary_slug": primary_slug,
        "secondary_slug": secondary_slug,
        "factory": factory,
        "contact": contact,
        "verifications": verifications,
        "confidence": confidence,
        "placeholder_cn": False,
        "location_inferred": inferred_loc,
        "email_invalid": bool(email_raw and not email),
        "has_evidence_url": bool(evidence_url),
        "taxonomy_remapped": False,
    }, None


def build_verified_sheet_record(
    row: dict[str, str],
    file_name: str,
    sheet_name: str,
    do_infer_location: bool,
) -> tuple[dict[str, Any] | None, str | None]:
    company_en = clean_str(row.get("company_name"))
    company_cn_raw = clean_str(row.get("chinese_name"))
    company_name = company_en or company_cn_raw
    if not company_name:
        return None, "missing_company_name"

    ind_id = clean_str(row.get("industry_id")) or ""
    sec_id = clean_str(row.get("secondary_category_id")) or ""
    primary_slug = PRIMARY_INDUSTRY_ID_TO_SLUG.get(ind_id)
    if not primary_slug:
        return None, "unmapped_industry"
    secondary_slug = SECONDARY_CATEGORY_CODE_MAP.get((ind_id, sec_id))
    taxonomy_remapped = (ind_id, sec_id) == ("4", "302")
    if not secondary_slug:
        secondary_slug = infer_secondary_slug(primary_slug, row.get("main_products"), company_en)

    province = clean_str(row.get("province"))
    city = clean_str(row.get("city"))
    inferred_loc = False
    if (not province or not city) and do_infer_location:
        inf_p, inf_c = infer_location(row.get("address_public"), company_en)
        province = province or inf_p
        city = city or inf_c
        inferred_loc = bool(province and city)
    if not province or not city:
        return None, "missing_location"

    placeholder_cn = is_placeholder_cn_name(company_cn_raw)
    company_cn = None if placeholder_cn else company_cn_raw

    supplier_type = map_supplier_type(row.get("supplier_type"))
    supply_evidence_type = map_supply_evidence_type(supplier_type, row.get("supply_evidence_type"))
    moq_level = map_moq_level(row.get("moq_level"))
    supply_model = map_supply_model(row.get("supply_model"))

    phone = clean_str(row.get("contact.verified_phone"))
    email_raw = clean_str(row.get("contact.verified_email"))
    email = email_raw if is_valid_email(email_raw) else None
    website = normalize_url(row.get("website_url"))

    internal_parts = []
    if clean_str(row.get("internal_notes")):
        internal_parts.append(row["internal_notes"].strip())
    if placeholder_cn and company_cn_raw:
        internal_parts.append(f"placeholder_cn_dropped={company_cn_raw}")
    if taxonomy_remapped:
        internal_parts.append(f"remapped_secondary_code=({ind_id},{sec_id})->{secondary_slug}")
    if inferred_loc:
        internal_parts.append("location_inferred_from_name_or_address")

    factory: dict[str, Any] = {
        "company_name": company_name,
        "chinese_name": company_cn,
        "province": province,
        "city": city,
        "district": clean_str(row.get("district")),
        "address_public": clean_str(row.get("address_public")) or f"{city}, {province}, China",
        "established_year": parse_year(row.get("established_year")),
        "employee_range": clean_str(row.get("employee_range")),
        "factory_size": clean_str(row.get("factory_size")),
        "annual_revenue_range": clean_str(row.get("annual_revenue_range")),
        "website_url": website,
        "moq": clean_str(row.get("moq")),
        "main_products": split_array(row.get("main_products")),
        "capabilities": split_array(row.get("capabilities")),
        "export_markets": split_array(row.get("export_markets")),
        "certifications": split_array(row.get("certifications")),
        "trade_terms": split_array(row.get("trade_terms")),
        "factory_type": clean_str(row.get("factory_type")),
        "supplier_type": supplier_type,
        "supply_evidence_type": supply_evidence_type,
        "moq_level": moq_level,
        "supply_model": supply_model,
        "supports_small_orders": parse_bool(row.get("supports_small_orders")),
        "supports_sample_orders": parse_bool(row.get("supports_sample_orders")),
        "supports_private_label": parse_bool(row.get("supports_private_label")),
        "overview": clean_str(row.get("overview")) or "",
        "seo_title": clean_str(row.get("seo_title")),
        "seo_description": clean_str(row.get("seo_description")),
        "source_notes": clean_str(row.get("source_notes")) or f"Imported from {file_name} [{sheet_name}]",
        "internal_notes": " | ".join(internal_parts) if internal_parts else None,
        "is_published": False,
        "is_indexable": False,
    }
    if clean_str(row.get("record_id")):
        factory["record_id"] = row["record_id"].strip()
    if clean_str(row.get("slug")):
        factory["slug"] = row["slug"].strip()

    contact = None
    if phone or email:
        contact = {
            "contact_person": clean_str(row.get("contact.contact_person")),
            "position": clean_str(row.get("contact.position")),
            "verified_phone": phone,
            "verified_email": email,
            "whatsapp": clean_str(row.get("contact.whatsapp")),
            "wechat": clean_str(row.get("contact.wechat")),
            "contact_verification_method": clean_str(row.get("contact.contact_verification_method")) or "Workbook import",
            "is_locked": True,
            "is_active": parse_bool(row.get("contact.is_active")) if clean_str(row.get("contact.is_active")) else True,
            "internal_notes": clean_str(row.get("contact.internal_notes")),
        }

    def build_ver(vtype: str) -> dict[str, Any]:
        raw_status = (clean_str(row.get(f"{vtype}.status")) or "pending").lower()
        method = clean_str(row.get(f"{vtype}.verification_method"))
        note = clean_str(row.get(f"{vtype}.evidence_note"))
        refs = split_array(row.get(f"{vtype}.evidence_references"))
        # 严格遵守 verification_records_verified_metadata_check
        status = "verified" if (raw_status == "verified" and method and note) else "pending"
        return {
            "verification_type": vtype,
            "status": status,
            "verification_method": method,
            "evidence_note": note,
            "evidence_references": refs,
            "internal_note": clean_str(row.get(f"{vtype}.internal_note")),
        }

    verifications = [
        build_ver("government_registration"),
        build_ver("business_contact"),
        build_ver("supply_evidence"),
    ]

    return {
        "primary_slug": primary_slug,
        "secondary_slug": secondary_slug,
        "factory": factory,
        "contact": contact,
        "verifications": verifications,
        "confidence": "verified" if all(v["status"] == "verified" for v in verifications) else "partial",
        "placeholder_cn": placeholder_cn,
        "location_inferred": inferred_loc,
        "email_invalid": bool(email_raw and not email),
        "has_evidence_url": bool(website),
        "taxonomy_remapped": taxonomy_remapped,
    }, None


def supabase_headers(service_key: str, prefer: str | None = None) -> dict[str, str]:
    headers = {"apikey": service_key, "Content-Type": "application/json"}
    if not (service_key.startswith("sb_secret_") or service_key.startswith("sb_publishable_")):
        headers["Authorization"] = f"Bearer {service_key}"
    if prefer:
        headers["Prefer"] = prefer
    return headers


def supabase_request(
    base_url: str,
    service_key: str,
    method: str,
    path: str,
    payload: Any = None,
    prefer: str | None = None,
) -> Any:
    url = f"{base_url.rstrip('/')}{path}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=supabase_headers(service_key, prefer))
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Supabase {method} {path} 失败 ({err.code}): {body[:300]}") from err


def fetch_industry_id_map(base_url: str, service_key: str) -> dict[str, str]:
    rows = supabase_request(base_url, service_key, "GET", "/rest/v1/industries?select=id,slug,parent_id&limit=500") or []
    return {r["slug"]: r["id"] for r in rows if r.get("slug") and r.get("id")}


def fetch_existing_factories(base_url: str, service_key: str) -> tuple[set[str], set[str], set[str]]:
    record_ids: set[str] = set()
    slugs: set[str] = set()
    company_keys: set[str] = set()
    offset = 0
    while True:
        rows = supabase_request(
            base_url, service_key, "GET",
            f"/rest/v1/factories?select=record_id,slug,company_name&limit=1000&offset={offset}",
        ) or []
        for r in rows:
            if r.get("record_id"):
                record_ids.add(r["record_id"].strip().lower())
            if r.get("slug"):
                slugs.add(r["slug"].strip().lower())
            if r.get("company_name"):
                company_keys.add(normalize_name_key(r["company_name"]))
        if len(rows) < 1000:
            break
        offset += 1000
    return record_ids, slugs, company_keys


def load_other_names_for_compare(other_path: str) -> tuple[set[str], str]:
    sheets = list_xlsx_sheets(other_path)
    _, sname, tpath = resolve_sheet(sheets, None, None)
    headers, rows = read_xlsx_dicts(other_path, tpath)
    fmt = detect_format(headers, None)
    col = "公司英文名" if fmt == "contact-master" else "company_name"
    return {normalize_name_key(r.get(col)) for r in rows if r.get(col)}, f"{os.path.basename(other_path)} [{sname}]"


def main() -> int:
    parser = argparse.ArgumentParser(description="将本地核验 Excel 导入 FactoryRoster 2.0 Supabase 数据库")
    parser.add_argument("--file", required=True, help="Excel 文件路径")
    parser.add_argument("--sheet", help="工作表索引（1-based）或名称")
    parser.add_argument("--format", dest="fmt", choices=("contact-master", "verified-sheet"), help="强制指定格式")
    parser.add_argument("--min-confidence", choices=("high", "medium", "all"), default="medium", help="contact-master 最低置信度（默认 medium）")
    parser.add_argument("--infer-location", action="store_true", help="允许从地址或英文公司名前缀推断缺失省市（默认关闭）")
    parser.add_argument("--compare-with", help="可选：与另一份 Excel 做英文公司名重合度比对")
    parser.add_argument("--limit", type=int, default=0, help="最多处理记录数（0 不限）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", dest="apply", action="store_false", default=False, help="仅预览统计，不写数据库（默认）")
    mode.add_argument("--apply", dest="apply", action="store_true", help="显式执行数据库写入（默认保持未发布状态）")
    args = parser.parse_args()

    file_path = os.path.abspath(args.file)
    if not os.path.isfile(file_path):
        print(f"错误：找不到文件 {file_path}", file=sys.stderr)
        return 1

    sheets = list_xlsx_sheets(file_path)
    sidx, sname, tpath = resolve_sheet(sheets, args.sheet, args.fmt)
    headers, rows = read_xlsx_dicts(file_path, tpath)
    fmt = detect_format(headers, args.fmt)
    file_name = os.path.basename(file_path)

    skipped = collections.Counter()
    industry_counts = collections.Counter()
    placeholder_cn_count = 0
    location_inferred_count = 0
    invalid_email_count = 0
    remapped_count = 0
    all_3_verified = 0
    with_contact = 0
    with_website = 0
    seen_company_keys: set[str] = set()
    in_batch_dups = 0
    prepared: list[dict[str, Any]] = []

    for row in rows:
        item, reason = (
            build_contact_master_record(row, file_name, sname, args.infer_location)
            if fmt == "contact-master"
            else build_verified_sheet_record(row, file_name, sname, args.infer_location)
        )
        if reason or item is None:
            skipped[reason or "unknown"] += 1
            continue
        if fmt == "contact-master":
            conf = item["confidence"]
            if args.min_confidence == "high" and conf != "high":
                skipped["low_confidence"] += 1
                continue
            if args.min_confidence == "medium" and conf not in ("high", "medium"):
                skipped["low_confidence"] += 1
                continue

        ck = normalize_name_key(item["factory"]["company_name"])
        if ck in seen_company_keys:
            in_batch_dups += 1
            skipped["in_batch_duplicate"] += 1
            continue
        seen_company_keys.add(ck)

        industry_counts[item["primary_slug"]] += 1
        if item["placeholder_cn"]:
            placeholder_cn_count += 1
        if item["location_inferred"]:
            location_inferred_count += 1
        if item["email_invalid"]:
            invalid_email_count += 1
        if item["taxonomy_remapped"]:
            remapped_count += 1
        if item["contact"]:
            with_contact += 1
        if item["factory"].get("website_url"):
            with_website += 1
        if all(v["status"] == "verified" for v in item["verifications"]):
            all_3_verified += 1

        prepared.append(item)
        if args.limit and len(prepared) >= args.limit:
            break

    print("=== FactoryRoster 2.0 Excel 导入评估报告 ===")
    print(f"模式: {'APPLY（执行写入，默认未发布）' if args.apply else 'DRY-RUN（仅预览，未写数据库）'}")
    print(f"文件: {file_name}")
    print(f"工作表: [{sidx}] {sname}  |  识别格式: {fmt}")
    print(f"选项: min_confidence={args.min_confidence if fmt == 'contact-master' else 'N/A'} | infer_location={args.infer_location}")
    print(f"读取总行数: {len(rows)} | 可导入候选: {len(prepared)}")
    if skipped:
        print("跳过明细:", dict(skipped))
    print(f"数据质量指标: 有联系方式={with_contact} | 有官网={with_website} | 三项核验齐全={all_3_verified} | 占位中文名已置空={placeholder_cn_count} | 推断省市={location_inferred_count} | 无效邮箱已置空={invalid_email_count} | 跨行业类目修正={remapped_count} | 批内同名去重={in_batch_dups}")
    print("一级行业分布:")
    for slug, cnt in industry_counts.most_common():
        print(f"  - {slug}: {cnt}")

    if args.compare_with:
        other_path = os.path.abspath(args.compare_with)
        if os.path.isfile(other_path):
            other_keys, other_label = load_other_names_for_compare(other_path)
            overlap = seen_company_keys & other_keys
            print(f"跨表比对（vs {other_label}）: 重合英文公司名 = {len(overlap)} 家")
        else:
            print(f"警告：对比文件不存在：{other_path}")

    print("\n前 5 条脱敏预览:")
    for i, item in enumerate(prepared[:5], start=1):
        f = item["factory"]
        c = item["contact"]
        ver_str = "/".join(f"{v['verification_type'][:3]}:{v['status'][0]}" for v in item["verifications"])
        print(
            f"  [{i}] {f['company_name']} | 中文={f.get('chinese_name') or '-'} "
            f"| {f['province']}/{f['city']} | {item['secondary_slug']} "
            f"| 电话={mask_phone(c['verified_phone'] if c else None)} | 邮箱={mask_email(c['verified_email'] if c else None)} "
            f"| 核验={ver_str}"
        )

    if not args.apply:
        print("\n提示：当前为 DRY-RUN 模式，未对数据库进行任何修改。")
        return 0

    if not prepared:
        print("\n无可导入记录，已退出。")
        return 0

    env_local = load_dotenv(os.path.join(REPO_ROOT, ".env.local"))
    base_url = (os.environ.get("NEXT_PUBLIC_SUPABASE_URL") or env_local.get("NEXT_PUBLIC_SUPABASE_URL") or "").strip()
    service_key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or env_local.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    if not base_url or not service_key:
        print("错误：缺少 NEXT_PUBLIC_SUPABASE_URL 或 SUPABASE_SERVICE_ROLE_KEY（请检查环境变量或 FactoryRoster2.0/.env.local）。", file=sys.stderr)
        return 1

    print("\n正在拉取线上 industries 与已有 factories 做幂等防重...")
    industry_map = fetch_industry_id_map(base_url, service_key)
    existing_rids, existing_slugs, existing_names = fetch_existing_factories(base_url, service_key)

    inserted = 0
    skipped_existing = 0
    failed = 0
    for item in prepared:
        f = dict(item["factory"])
        ck = normalize_name_key(f["company_name"])
        rid_key = (f.get("record_id") or "").lower()
        slug_key = (f.get("slug") or "").lower()
        if (rid_key and rid_key in existing_rids) or (slug_key and slug_key in existing_slugs) or ck in existing_names:
            skipped_existing += 1
            continue

        ind_id = industry_map.get(item["primary_slug"])
        sec_id = industry_map.get(item["secondary_slug"])
        if not ind_id or not sec_id:
            print(f"  跳过（数据库缺少行业 slug）: {f['company_name']} -> {item['primary_slug']} / {item['secondary_slug']}", file=sys.stderr)
            failed += 1
            continue

        f["industry_id"] = ind_id
        f["secondary_category_id"] = sec_id
        try:
            created = supabase_request(base_url, service_key, "POST", "/rest/v1/factories", payload=f, prefer="return=representation")
            factory_id = created[0]["id"]
            if item["contact"]:
                contact_payload = dict(item["contact"])
                contact_payload["factory_id"] = factory_id
                supabase_request(
                    base_url, service_key, "POST",
                    "/rest/v1/factory_contacts?on_conflict=factory_id",
                    payload=contact_payload,
                    prefer="resolution=merge-duplicates,return=minimal",
                )
            for ver in item["verifications"]:
                vtype = ver["verification_type"]
                ver_payload = {k: v for k, v in ver.items() if k != "verification_type"}
                supabase_request(
                    base_url, service_key, "PATCH",
                    f"/rest/v1/verification_records?factory_id=eq.{urllib.parse.quote(factory_id)}&verification_type=eq.{urllib.parse.quote(vtype)}",
                    payload=ver_payload,
                    prefer="return=minimal",
                )
            inserted += 1
        except RuntimeError as err:
            failed += 1
            print(f"  写入失败: {f['company_name']} -> {err}", file=sys.stderr)

    print(f"\n导入完成：成功写入 {inserted} 条（保持未发布待审核状态），跳过已存在 {skipped_existing} 条，失败 {failed} 条。")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
