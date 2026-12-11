"""The component database: supplier answers, category sheets, the workbook and its DbLib.

Nothing here reaches a supplier: answers are made up in the shape LCSC and JLCPCB give them, and
the part numbers are invented. Tests that write a workbook need ``openpyxl`` and are skipped
without it; reading, checking and choosing are tested with the standard library alone.
"""

import datetime
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from hwdesign import libdb, library, mcp_server, suppliers
from hwdesign.altium.dblib import read_dblib

from .builders import SheetBuilder, write_pcblib, write_schlib, write_xlsx
from .test_cli_mcp import run

try:
    import openpyxl
except ImportError:  # the tools read without it; only writing needs it
    openpyxl = None

needs_openpyxl = unittest.skipUnless(openpyxl, "writing the workbook needs openpyxl")
ON_WINDOWS = sys.platform == "win32"
TODAY = datetime.date.today().isoformat()

OLDER_HEADER = [
    "LCSC_Part_Number", "Component_Type", "Value", "Tolerance", "Voltage", "Power_Rating_W", "Dielectric", "Package",
    "Construction", "Temperature_Coefficient_ppm_C", "Operating_Temperature_C", "Manufacturer", "PartNumber", "Supplier",
    "Description", "Datasheet_URL", "Source_URL", "Data_Checked_Date", "Library Ref", "Footprint Ref", "Library Path",
    "Footprint Path", "Record_Status", "Catalog_Part_Number", "Supplier_Part_Number", "Mounting_Type",
    "Min_Operating_Temp_C", "Max_Operating_Temp_C", "Source_Notes",
] + list(libdb.ADDED_TO_OLDER_SHEETS)


def lcsc_answer(code="C100001", model="TEST-10K-0603", brand="UNI-ROYAL", package="0603", category="Chip Resistor - Surface Mount",
                parent="Resistors", stock=250000, prices=((100, 0.0017), (1000, 0.0014)), parameters=None):
    """An answer in the shape of LCSC's product service."""
    return {
        "code": 200,
        "result": {
            "productCode": code, "productModel": model, "brandNameEn": brand, "encapStandard": package,
            "catalogName": category, "parentCatalogName": parent, "productIntroEn": f"{model} as LCSC describes it",
            "stockNumber": stock, "minBuyNumber": 100, "productCycle": "normal", "pdfUrl": f"https://example.com/{code}.pdf",
            "isRohsCert": True,
            "productPriceList": [{"ladder": quantity, "usdPrice": price} for quantity, price in prices],
            "paramVOList": [{"paramNameEn": name, "paramValueEn": value} for name, value in (parameters or {}).items()],
        },
    }


RESISTOR_PARAMETERS = {
    "Resistance": "10kΩ", "Power(Watts)": "100mW", "Voltage Rating": "75V", "Type": "Thick Film Resistor",
    "Temperature Coefficient": "±100ppm/℃", "Tolerance": "±1%", "Operating Temperature": "-55℃~+155℃",
}


def product(**overrides):
    """A part as ``lcsc_product`` returns it."""
    return suppliers.normalise_lcsc(lcsc_answer(**overrides)["result"], checked=TODAY)


def library_folder(root: Path) -> Path:
    """A reference library: the two folders with a few symbols and footprints."""
    write_schlib(root / "SchLib" / "Schematic.SchLib", ["Resistor", "Capacitor"])
    write_schlib(root / "SchLib" / "Regulator.SchLib", ["LM1117", "TPS5430"])
    write_pcblib(root / "PcbLib" / "PCBlib.PcbLib", ["0603_R", "0603_C", "SOT-223", "RF_MODULE_16"])
    return root


def symbol_path(root: Path, file_name: str = "Schematic.SchLib") -> str:
    return str(root / "SchLib" / file_name)


def footprint_path(root: Path, file_name: str = "PCBlib.PcbLib") -> str:
    return str(root / "PcbLib" / file_name)


def older_row(root: Path, part_number: str, value: str = "10kΩ", lcsc: str = "", **more) -> dict:
    row = {
        "PartNumber": part_number, "Component_Type": "Resistor", "Value": value, "Tolerance": "±1%", "Voltage": 75,
        "Power_Rating_W": 0.1, "Package": "0603", "Manufacturer": "UNI-ROYAL", "Description": f"{value} resistor",
        "Library Ref": "Resistor", "Library Path": symbol_path(root), "Footprint Ref": "0603_R",
        "Footprint Path": footprint_path(root), "LCSC_Part_Number": lcsc, "Supplier": "LCSC" if lcsc else "",
        "Data_Checked_Date": "2026-01-15",
    }
    row.update(more)
    return row


def as_table(header, rows):
    return [list(header)] + [[row.get(name, "") for name in header] for row in rows]


def write_dblib(path: Path, workbook: Path, tables=("Resistors",)) -> Path:
    lines = [
        "[OutputDatabaseLinkFile]", "Version=1.1", "[DatabaseLinks]",
        f'ConnectionString=Provider=Microsoft.ACE.OLEDB.12.0;Data Source={workbook};Extended Properties="Excel 8.0;HDR=Yes;IMEX=1"',
        "AddMode=3", "LibraryDatabaseType=Microsoft Excel", f"LibraryDatabasePath={workbook}", "DatabasePathRelative=0",
    ]
    for number, table in enumerate(tables, start=1):
        lines += [f"[Table{number}]", "SchemaName=", f"TableName={table}$", "Enabled=True", "UserWhere=0", "UserWhereText="]
    lines += ["[FieldMap1]", f"Options=FieldName={tables[0]}$.PartNumber|TableNameOnly={tables[0]}$|FieldNameOnly=PartNumber|FieldType=0|ParameterName=PartNumber"]
    path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8", newline="")
    return path


def write_workbook(path: Path, sheets: dict) -> Path:
    """A workbook as Excel or openpyxl writes it: ``sheets`` maps a name to (header, rows)."""
    book = openpyxl.Workbook()
    book.remove(book.active)
    for name, (header, rows) in sheets.items():
        worksheet = book.create_sheet(name)
        worksheet.append(list(header))
        for row in rows:
            worksheet.append([row.get(column) for column in header])
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)
    return path


# ------------------------------------------------------------------ suppliers

class LcscNumberTests(unittest.TestCase):
    def test_the_forms_a_number_is_given_in(self):
        for text in ("C8963", "c8963", " 8963 ", "https://www.lcsc.com/product-detail/C8963.html",
                     "https://www.lcsc.com/product-detail/Chip-Resistor_UNI-ROYAL_C8963.html"):
            self.assertEqual(suppliers.lcsc_code(text), "C8963", text)

    def test_what_is_not_a_number(self):
        for text in ("", None, "TPS5430", "C12A", "C"):
            self.assertEqual(suppliers.lcsc_code(text), "", text)


class LcscProductTests(unittest.TestCase):
    def setUp(self):
        self.cache = Path(tempfile.mkdtemp()) / "lcsc"
        self.asked = []

    def fetch(self, answer):
        def fetcher(url, payload):
            self.asked.append(url)
            return answer
        return fetcher

    def test_the_answer_is_reduced_to_what_the_database_uses(self):
        answer = lcsc_answer(prices=((1000, 0.0014), (100, 0.0017)), parameters={**RESISTOR_PARAMETERS, "Features": "-"})
        answer["result"]["productPriceList"].append({"ladder": "many", "usdPrice": 1})
        part = suppliers.lcsc_product("c100001", self.cache, fetch=self.fetch(answer))
        self.assertEqual(
            (part["lcsc"], part["mpn"], part["manufacturer"], part["package"], part["stock"], part["moq"], part["lifecycle"]),
            ("C100001", "TEST-10K-0603", "UNI-ROYAL", "0603", 250000, 100, "normal"),
        )
        self.assertEqual((part["parent_category"], part["category"]), ("Resistors", "Chip Resistor - Surface Mount"))
        self.assertEqual(part["prices"], [[100, 0.0017], [1000, 0.0014]])  # ordered; the unreadable step left out
        self.assertEqual(part["parameters"]["Resistance"], "10kΩ")
        self.assertNotIn("Features", part["parameters"])  # LCSC writes "-" for a parameter it does not know
        self.assertEqual(part["url"], "https://www.lcsc.com/product-detail/C100001.html")
        self.assertEqual(part["checked"], TODAY)
        self.assertIn("productCode=C100001", self.asked[0])

    def test_an_answer_is_kept_and_not_asked_for_again(self):
        first = suppliers.lcsc_product("C100001", self.cache, fetch=self.fetch(lcsc_answer()))
        second = suppliers.lcsc_product("C100001", self.cache, fetch=self.fetch(lcsc_answer(stock=1)))
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(second, first)
        self.assertEqual(suppliers.cached_product("C100001", self.cache)["stock"], 250000)

    def test_an_old_answer_is_asked_for_again(self):
        suppliers.lcsc_product("C100001", self.cache, fetch=self.fetch(lcsc_answer()))
        two_days_ago = time.time() - 48 * 3600
        os.utime(self.cache / "C100001.json", (two_days_ago, two_days_ago))
        self.assertIsNone(suppliers.cached_product("C100001", self.cache, max_age_hours=24))
        self.assertEqual(suppliers.cached_product("C100001", self.cache, max_age_hours=None)["stock"], 250000)
        fresh = suppliers.lcsc_product("C100001", self.cache, max_age_hours=24, fetch=self.fetch(lcsc_answer(stock=90)))
        self.assertEqual((fresh["stock"], len(self.asked)), (90, 2))

    def test_a_part_lcsc_does_not_list_is_remembered_as_missing(self):
        nothing = {"code": 200, "result": None}
        self.assertIsNone(suppliers.lcsc_product("C999", self.cache, fetch=self.fetch(nothing)))
        self.assertTrue(json.loads((self.cache / "C999.json").read_text(encoding="utf-8"))["missing"])
        self.assertIsNone(suppliers.lcsc_product("C999", self.cache, fetch=self.fetch(lcsc_answer(code="C999"))))
        self.assertEqual(len(self.asked), 1)

    def test_what_is_not_an_lcsc_number_is_refused(self):
        with self.assertRaises(suppliers.SupplierError):
            suppliers.lcsc_product("TPS5430", self.cache, fetch=self.fetch(lcsc_answer()))
        self.assertEqual(self.asked, [])

    def test_the_price_at_a_quantity(self):
        prices = [[1000, 0.0014], [100, 0.0017], [5000, 0.0012]]
        self.assertEqual(suppliers.unit_price(prices, 100), (0.0017, 100))
        self.assertEqual(suppliers.unit_price(prices, 999), (0.0017, 100))
        self.assertEqual(suppliers.unit_price(prices, 1000), (0.0014, 1000))
        self.assertEqual(suppliers.unit_price(prices, 10), (0.0017, 100))  # the least one can order
        self.assertEqual(suppliers.unit_price([]), (None, None))


class _Response:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_exception) -> bool:
        return False

    def read(self) -> bytes:
        return self.body


class HttpTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("RETRY_WAITS_S", (0.0, 0.0, 0.0)), ("REQUEST_SPACING_S", 0.0)):
            patcher = mock.patch.object(suppliers, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_refused_request_is_tried_again(self):
        answers = [urllib.error.URLError("refused"), ConnectionResetError("cut off"), _Response(b'{"code": 200}')]
        requests = []

        def urlopen(request, timeout=None):
            requests.append(request)
            answer = answers[len(requests) - 1]
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.object(suppliers.urllib.request, "urlopen", urlopen):
            self.assertEqual(suppliers.http_json("https://parts.example/one"), {"code": 200})
        self.assertEqual(len(requests), 3)
        self.assertIsNone(requests[0].data)

    def test_a_supplier_that_never_answers_is_reported(self):
        def urlopen(request, timeout=None):
            raise urllib.error.URLError("timed out")

        with mock.patch.object(suppliers.urllib.request, "urlopen", urlopen):
            with self.assertRaises(suppliers.SupplierError) as failure:
                suppliers.http_json("https://parts.example/one")
        self.assertIn("parts.example did not answer", str(failure.exception))

    def test_a_payload_is_posted_as_json(self):
        seen = []

        def urlopen(request, timeout=None):
            seen.append(request)
            return _Response(b"{}")

        with mock.patch.object(suppliers.urllib.request, "urlopen", urlopen):
            suppliers.http_json("https://parts.example/search", {"keyword": "10k"})
        self.assertEqual(json.loads(seen[0].data.decode("utf-8")), {"keyword": "10k"})
        self.assertIn("application/json", seen[0].get_header("Content-type"))


def search_answer(*items):
    return {"data": {"componentPageInfo": {"list": list(items)}}}


def search_hit(code, model="TEST-PART", brand="YAGEO", library_type="expand", preferred=False, stock=1000):
    return {
        "componentCode": code, "componentModelEn": model, "componentBrandEn": brand, "componentSpecificationEn": "0603",
        "describe": f"{model} at JLCPCB", "firstSortName": "Resistors", "secondSortName": "Chip Resistor - Surface Mount",
        "componentLibraryType": library_type, "preferredComponentFlag": preferred, "stockCount": stock,
    }


class SearchTests(unittest.TestCase):
    def test_hits_carry_the_lcsc_number_and_the_assembly_class(self):
        asked = []

        def fetch(url, payload):
            asked.append((url, payload))
            return search_answer(
                search_hit("C100001", library_type="base"),
                search_hit("C100002", preferred=True),
                search_hit("C100003"),
                search_hit("C9900012345"),   # a part a customer consigned to JLCPCB
                search_hit(""),
            )

        hits = suppliers.search_parts("10k 0603", limit=500, fetch=fetch)
        self.assertEqual([(hit["lcsc"], hit["jlcpcb_class"]) for hit in hits],
                         [("C100001", "Basic"), ("C100002", "Preferred"), ("C100003", "Extended")])
        self.assertEqual((hits[0]["mpn"], hits[0]["manufacturer"], hits[0]["package"], hits[0]["jlcpcb_stock"]), ("TEST-PART", "YAGEO", "0603", 1000))
        url, payload = asked[0]
        self.assertEqual(url, suppliers.JLCPCB_SEARCH_URL)
        self.assertEqual((payload["keyword"], payload["pageSize"]), ("10k 0603", 100))

    def test_no_hits(self):
        self.assertEqual(suppliers.search_parts("nothing", fetch=lambda url, payload: {"data": None}), [])

    def test_the_listings_of_exactly_one_part_number(self):
        def fetch(url, payload):
            return search_answer(search_hit("C100001", model="TEST-R-2K2"), search_hit("C100002", model="TEST-R-2K2-A"),
                                 search_hit("C100003", model="test-r-2k2 "), search_hit("C100004", model="TEST-R-22K"))

        self.assertEqual([hit["lcsc"] for hit in suppliers.listings_of("TEST-R-2K2", fetch=fetch)], ["C100001", "C100003"])
        self.assertEqual(suppliers.listings_of("TEST-R-1K", fetch=fetch), [])


class PolicyTests(unittest.TestCase):
    """In stock, an accepted maker, more stock, then cheaper."""

    @staticmethod
    def part(code, stock, price, maker="YAGEO"):
        return {"lcsc": code, "manufacturer": maker, "stock": stock, "prices": [[100, price]]}

    def setUp(self):
        self.parts = [
            self.part("none-in-stock", 0, 0.0001),
            self.part("unknown-maker", 90_000_000, 0.0005, maker="Shenzhen Nobody Elec"),
            self.part("less-stock", 50_000, 0.001),
            self.part("dearer", 5_000_000, 0.003),
            self.part("cheaper", 1_000_000, 0.002),
        ]

    def order(self, **options):
        return [part["lcsc"] for part in suppliers.rank_by_policy(self.parts, **options)]

    def test_the_order_of_choice(self):
        # "cheaper" and "dearer" are stocked alike (millions): the price decides between them.
        self.assertEqual(self.order(), ["cheaper", "dearer", "less-stock", "unknown-maker", "none-in-stock"])

    def test_without_a_view_on_makers_stock_decides(self):
        self.assertEqual(self.order(prefer_established=False), ["unknown-maker", "cheaper", "dearer", "less-stock", "none-in-stock"])

    def test_above_high_stock_the_price_decides(self):
        plenty = [self.part("three-million", 3_300_000, 0.0109), self.part("half-a-million", 452_900, 0.0052), self.part("forty-thousand", 42_100, 0.001)]
        self.assertEqual([part["lcsc"] for part in suppliers.rank_by_policy(plenty)], ["half-a-million", "three-million", "forty-thousand"])
        self.assertEqual([suppliers.stock_level(stock) for stock in (0, None, 7, 999, 42_100, 99_999, 100_000, 90_000_000)], [0, 0, 1, 3, 5, 5, 6, 6])

    def test_the_engineers_own_list_of_makers_replaces_the_proposed_one(self):
        self.assertEqual(self.order(makers=["Shenzhen Nobody Elec"])[0], "unknown-maker")

    def test_makers_as_lcsc_writes_them(self):
        for name in ("TI", "Texas Instruments", "YAGEO", "UNI-ROYAL(Uniroyal Elec)", "STMicroelectronics"):
            self.assertTrue(suppliers.established(name), name)
        for name in ("", "Shenzhen Nobody Elec", "ST(Semtech)"):
            self.assertFalse(suppliers.established(name), name)
        self.assertTrue(suppliers.established("Nobody Elec", makers=["nobody elec"]))
        self.assertFalse(suppliers.established("TI", makers=["Nobody Elec"]))


# ------------------------------------------------------------------ sheets, rows

class SheetRuleTests(unittest.TestCase):
    def test_lcsc_categories_go_to_their_sheet(self):
        cases = [
            ("Resistors", "Chip Resistor - Surface Mount", "Resistors"),
            ("Capacitors", "Multilayer Ceramic Capacitors MLCC - SMD/SMT", "Capacitors"),
            ("Inductors, Coils, Chokes", "Fixed Inductors", "Inductors"),
            ("Filters", "Ferrite Beads", "Inductors"),
            ("Diodes", "Schottky Diodes", "Diodes"),
            ("Circuit Protection", "ESD and Surge Protection (TVS/ESD)", "Diodes"),
            ("Transistors/Thyristors", "TVS Diodes", "Diodes"),
            ("Circuit Protection", "Resettable Fuses", "Protection"),
            ("Optoelectronics", "LED Indication - Discrete", "LEDs_Opto"),
            ("Optoisolators", "Transistor, Photovoltaic Output Optoisolators", "LEDs_Opto"),
            ("Transistors/Thyristors", "Single FETs, MOSFETs", "Transistors"),
            ("Transistors/Thyristors", "TRIACs", "Transistors"),
            ("Power Management (PMIC)", "DC-DC Converters", "Power_ICs"),
            ("Power Management (PMIC)", "Voltage Regulators - Linear, Low Drop Out (LDO) Regulators", "Power_ICs"),
            ("Interface", "RS-485/RS-422 ICs", "Interface_ICs"),
            ("Amplifiers/Comparators", "Operational Amplifier", "Analog_ICs"),
            ("Analog ICs", "Analog Switches / Multiplexers", "Analog_ICs"),
            ("Memory", "EEPROM", "Logic_Memory"),
            ("Logic", "Shift Registers", "Logic_Memory"),
            ("Clock/Timing", "Real-time Clocks (RTC)", "Logic_Memory"),
            ("Embedded Processors & Controllers", "Microcontrollers (MCU/MPU/SOC)", "Microcontrollers"),
            ("IoT/Communication Modules", "WiFi Modules", "Modules"),
            ("Sensors", "Temperature Sensors", "Sensors"),
            ("Connectors", "Wire To Board Connector", "Connectors"),
            ("Crystals, Oscillators, Resonators", "Crystals", "Crystals"),
            ("Switches", "Tactile Switches", "Switches_Relays"),
            ("Relays", "Power Relays", "Switches_Relays"),
            ("Hardware/Fasteners", "Standoffs", "Mechanical"),
        ]
        for parent, category, sheet in cases:
            self.assertEqual(libdb.sheet_for(parent, category), sheet, f"{parent} / {category}")

    def test_a_category_no_rule_knows_is_left_to_the_engineer(self):
        self.assertIsNone(libdb.sheet_for("Something New", "Unheard Of"))

    def test_sheet_names_are_valid_table_names(self):
        self.assertEqual(len(set(libdb.SHEET_NAMES)), len(libdb.SHEET_NAMES))
        for name in libdb.SHEET_NAMES:
            self.assertRegex(name, r"^[A-Za-z][A-Za-z0-9_]*$")
        self.assertEqual(libdb.SHEET_NAMES[:2], ("Capacitors", "Resistors"))

    def test_mounting(self):
        self.assertEqual(libdb.mounting_type("0603"), "SMD")
        self.assertEqual(libdb.mounting_type("SOT-23"), "SMD")
        self.assertEqual(libdb.mounting_type("TO-220"), "Through Hole")
        self.assertEqual(libdb.mounting_type("Custom", {"Mounting Type": "Through Hole"}), "Through Hole")
        self.assertEqual(libdb.mounting_type(""), "")


class RowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()) / "Library"

    def test_a_row_from_lcsc(self):
        part = product(code="C200001", model="TEST-LDO-33", brand="UMW", package="SOT-223", parent="Power Management (PMIC)",
                       category="Voltage Regulators - Linear, Low Drop Out (LDO) Regulators", stock=120000,
                       parameters={"Output Voltage": "3.3V", "Operating Temperature": "-40℃~+125℃"})
        row = libdb.row_from_product(part, "Power_ICs", self.root, "LM1117", "Regulator.SchLib", "SOT-223", "PCBlib.PcbLib", notes="3.3 V rail", mouser="000-TEST")
        self.assertLessEqual(set(row), set(libdb.STANDARD_COLUMNS))
        self.assertEqual((row["PartNumber"], row["Comment"], row["Manufacturer"], row["Package"]), ("TEST-LDO-33", "TEST-LDO-33", "UMW", "SOT-223"))
        self.assertEqual(row["Component_Type"], "Voltage Regulators - Linear, Low Drop Out (LDO) Regulators")
        self.assertEqual((row["Library Ref"], row["Library Path"]), ("LM1117", str(self.root / "SchLib" / "Regulator.SchLib")))
        self.assertEqual((row["Footprint Ref"], row["Footprint Path"]), ("SOT-223", str(self.root / "PcbLib" / "PCBlib.PcbLib")))
        self.assertEqual((row["LCSC_Part_Number"], row["Supplier"], row["Catalog_Part_Number"], row["Mouser_Part_Number"]), ("C200001", "LCSC", "LCSC:C200001", "000-TEST"))
        self.assertEqual((row["LCSC_Stock"], row["LCSC_Price_USD"], row["LCSC_Price_Qty"], row["LCSC_MOQ"]), (120000, 0.0017, 100, 100))
        self.assertEqual((row["Mounting_Type"], row["Operating_Temperature"], row["Data_Checked_Date"]), ("SMD", "-40℃~+125℃", TODAY))
        self.assertEqual(row["Specifications"], "Output Voltage: 3.3V; Operating Temperature: -40℃~+125℃")
        self.assertIn("not checked against the datasheet", row["Record_Status"])
        self.assertEqual((row["Preferred"], row["Source_Notes"]), ("", "3.3 V rail"))  # preferred is the engineer's mark only

    def test_the_principal_value_comes_from_the_parameter_of_the_sheet(self):
        coil = product(parent="Inductors, Coils, Chokes", category="Fixed Inductors", parameters={"Inductance": "10uH", "Rated Current": "2A"})
        self.assertEqual(libdb.row_from_product(coil, "Inductors", self.root, "L", "S.SchLib", "F", "P.PcbLib")["Value"], "10uH")
        self.assertEqual(libdb.row_from_product(coil, "Inductors", self.root, "L", "S.SchLib", "F", "P.PcbLib", value="10 µH")["Value"], "10 µH")
        self.assertEqual(libdb.row_from_product(coil, "Power_ICs", self.root, "L", "S.SchLib", "F", "P.PcbLib")["Value"], "")

    def test_a_fresh_answer_changes_only_the_supply_cells(self):
        update = libdb.supply_update(product(stock=5, prices=((10, 0.5), (100, 0.4))))
        self.assertEqual(update, {"LCSC_Stock": 5, "LCSC_Price_USD": 0.4, "LCSC_Price_Qty": 100, "LCSC_MOQ": 100, "Lifecycle": "normal",
                                  "LCSC_Stock_Date": TODAY})
        self.assertEqual(libdb.supply_update(product(), jlcpcb_class="Basic")["JLCPCB_Class"], "Basic")

    def test_a_refresh_fills_an_unknown_maker_and_never_replaces_a_known_one(self):
        answer = product(model="TEST-R-10K", brand="UNI-ROYAL", stock=7)
        update, remark = libdb.refresh_update({"PartNumber": "test-r-10k", "Manufacturer": "Unknown"}, answer)
        self.assertEqual((update["Manufacturer"], update["LCSC_Stock"], remark), ("UNI-ROYAL", 7, ""))
        update, remark = libdb.refresh_update({"PartNumber": "TEST-R-10K", "Manufacturer": "Uniroyal Electronics"}, answer)
        self.assertNotIn("Manufacturer", update)
        # LCSC calls the part something else: the pairing of the two numbers is in doubt, the maker is left alone.
        update, remark = libdb.refresh_update({"PartNumber": "TEST-R-12K", "Manufacturer": ""}, answer)
        self.assertNotIn("Manufacturer", update)
        self.assertEqual(remark, "C100001 is TEST-R-10K at LCSC, TEST-R-12K in the database")
        update, remark = libdb.refresh_update({"PartNumber": "TEST-R-10K"}, {"lcsc": "C100001", "missing": True, "checked": TODAY})
        self.assertEqual((update, remark), ({"LCSC_Stock": 0, "Lifecycle": "not listed by LCSC", "LCSC_Stock_Date": TODAY}, ""))

    def test_a_row_entered_by_hand_names_its_distributor(self):
        row = libdb.row_by_hand("TEST-RADIO-868", "Modules", self.root, "RADIO", "Modules.SchLib", "RF_MODULE_16", "PCBlib.PcbLib", manufacturer="HOPERF",
                                description="868 MHz radio module", package="SMD-16", mouser="000-TEST-RADIO", digikey="TEST-RADIO-ND")
        self.assertLessEqual(set(row), set(libdb.STANDARD_COLUMNS))
        self.assertEqual((row["Supplier"], row["Supplier_Part_Number"], row["Catalog_Part_Number"]), ("Mouser", "000-TEST-RADIO", "MOUSER:000-TEST-RADIO"))
        self.assertEqual((row["LCSC_Part_Number"], row["DigiKey_Part_Number"], row["Mounting_Type"]), ("", "TEST-RADIO-ND", "SMD"))
        self.assertIn("Entered by hand", row["Record_Status"])
        self.assertNotIn("LCSC_Stock", row)  # nothing is claimed about stock that was not read

    def test_quantities_as_lcsc_writes_them(self):
        for text, unit, expected in (("75V", "V", 75), ("6.3V", "V", 6.3), ("1kV", "V", 1000), ("200mW", "W", 0.2),
                                     ("62.5mW", "W", 0.0625), ("1/10W", "W", 0.1), ("1W", "W", 1)):
            self.assertAlmostEqual(libdb.quantity(text, unit), expected, msg=text)
        for text, unit in (("250VAC", "V"), ("100V~250V", "V"), ("", "V"), ("75V", "W"), ("1/0W", "W")):
            self.assertIsNone(libdb.quantity(text, unit), text)

    def test_an_older_sheet_gets_its_own_columns_filled(self):
        part = product(parameters=RESISTOR_PARAMETERS)
        row = libdb.row_from_product(part, "Resistors", self.root, "Resistor", "Schematic.SchLib", "0603_R", "PCBlib.PcbLib")
        fitted, left_out = libdb.fit_to_sheet(row, OLDER_HEADER, part)
        self.assertEqual(left_out, ["Comment", "Specifications"])
        self.assertLessEqual(set(fitted), set(OLDER_HEADER))
        self.assertEqual((fitted["Component_Type"], fitted["Value"], fitted["Tolerance"]), ("Resistor", "10kΩ", "±1%"))
        # Numbers without their unit: the symbol builds the text on the schematic from them.
        self.assertEqual((fitted["Voltage"], fitted["Power_Rating_W"], fitted["Temperature_Coefficient_ppm_C"]), (75, 0.1, 100))
        self.assertEqual((fitted["Min_Operating_Temp_C"], fitted["Max_Operating_Temp_C"]), (-55, 155))
        self.assertEqual((fitted["Operating_Temperature_C"], fitted["Construction"]), ("-55℃~+155℃", "Thick Film Resistor"))
        self.assertNotIn("Dielectric", fitted)  # for a resistor that LCSC parameter is a drift, not a dielectric

    def test_a_capacitor_keeps_its_dielectric(self):
        part = product(parent="Capacitors", category="Ceramic Capacitors",
                       parameters={"Capacitance": "100nF", "Temperature Coefficient": "X7R", "Tolerance": "±10%", "Voltage Rating": "50V"})
        row = libdb.row_from_product(part, "Capacitors", self.root, "Capacitor", "Schematic.SchLib", "0603_C", "PCBlib.PcbLib")
        fitted, _left_out = libdb.fit_to_sheet(row, OLDER_HEADER, part)
        self.assertEqual((fitted["Value"], fitted["Dielectric"], fitted["Voltage"], fitted["Construction"]), ("100nF", "X7R", 50, "Ceramic Capacitors"))
        self.assertNotIn("Temperature_Coefficient_ppm_C", fitted)

    def test_a_standard_sheet_takes_the_row_as_it_is(self):
        part = product(parameters=RESISTOR_PARAMETERS)
        row = libdb.row_from_product(part, "Diodes", self.root, "D", "S.SchLib", "F", "P.PcbLib")
        fitted, left_out = libdb.fit_to_sheet(row, libdb.STANDARD_COLUMNS, part)
        self.assertEqual((fitted, left_out), (row, []))


# ------------------------------------------------------------------ the library folders, checking

class LibraryFolderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = library_folder(Path(tempfile.mkdtemp()) / "Library")
        cls.contents = libdb.library_contents(cls.root)

    def test_names_are_read_from_the_library_files(self):
        self.assertEqual(self.contents["symbols"], {"Regulator.SchLib": ["LM1117", "TPS5430"], "Schematic.SchLib": ["Resistor", "Capacitor"]})
        self.assertEqual(self.contents["footprints"], {"PCBlib.PcbLib": ["0603_R", "0603_C", "SOT-223", "RF_MODULE_16"]})

    def test_the_first_footprint_is_read_behind_a_unicode_marker(self):
        marked = write_pcblib(self.root.parent / "Marked" / "Antenna.PcbLib", ["2450AT43A100", "PIFA_SMALL"], unicode_marker=True)
        self.assertEqual(libdb.footprint_names(marked), ["2450AT43A100", "PIFA_SMALL"])

    def test_models_are_found_by_the_words_of_their_name(self):
        found = libdb.find_models(self.contents, ["0603"])
        self.assertEqual([(item["kind"], item["name"], item["library"]) for item in found],
                         [("footprint", "0603_C", "PCBlib.PcbLib"), ("footprint", "0603_R", "PCBlib.PcbLib")])
        self.assertEqual([item["name"] for item in libdb.find_models(self.contents, ["lm", "1117"])], ["LM1117"])
        self.assertEqual([item["name"] for item in libdb.find_models(self.contents, ["r"], kind="symbol")], ["Resistor", "Capacitor"])
        self.assertEqual(libdb.find_models(self.contents, ["bga"]), [])


class CheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = library_folder(Path(tempfile.mkdtemp()) / "Library")
        cls.contents = libdb.library_contents(cls.root)

    def findings(self, sheets):
        workbook = write_xlsx(self.root / f"check_{len(os.listdir(self.root))}.xlsx", sheets)
        return libdb.check_database(libdb.read_tables(workbook), self.root, self.contents)

    def test_a_sound_database_has_no_findings(self):
        rows = [older_row(self.root, "TEST-R-10K", lcsc="C100001", LCSC_Stock=250000, LCSC_Price_USD=0.0017),
                older_row(self.root, "TEST-R-4K7", value="4.7kΩ", Mouser_Part_Number="000-TEST-4K7")]
        self.assertEqual(self.findings({"Resistors": as_table(OLDER_HEADER, rows)}), [])

    def test_every_kind_of_fault_is_named_once_with_examples(self):
        good = older_row(self.root, "TEST-R-10K", lcsc="C100001")
        faulty = [
            older_row(self.root, "test-r-10k", lcsc="C100002"),                                   # the key again, in other case
            older_row(self.root, "", lcsc="C100003"),                                             # no key
            older_row(self.root, "TEST-R-A", lcsc="C100004", **{"Library Ref": "Thermistor"}),     # no such symbol
            older_row(self.root, "TEST-R-B", lcsc="C100005", **{"Footprint Path": str(self.root / "PcbLib" / "Other.PcbLib")}),
            older_row(self.root, "TEST-R-C", lcsc="C100006", **{"Library Path": r"C:\Elsewhere\Schematic.SchLib"}),
            older_row(self.root, "TEST-R-D", lcsc="100007"),                                      # not of the form C1234
            older_row(self.root, "TEST-R-E", lcsc="C100008", Data_Checked_Date="11/02/2026"),
            older_row(self.root, "TEST-R-F", lcsc="C100009", LCSC_Stock="plenty"),
            older_row(self.root, "TEST-R-G", lcsc="C100010", **{"Footprint Ref": ""}),
            older_row(self.root, "TEST-R-H"),                                                     # nowhere to buy it
        ]
        findings = self.findings({
            "Resistors": as_table(OLDER_HEADER, [good]),
            "Diodes": as_table(OLDER_HEADER, faulty),
            "Scratch": as_table(["PartNumber", "Description"], [{"PartNumber": "TEST-X", "Description": "left over"}]),
        })
        found = {(finding["level"], finding["sheet"], finding["message"]): finding for finding in findings}
        expected = {
            ("error", "Diodes", "part number is in the database twice"),
            ("error", "Diodes", "row without a part number"),
            ("warning", "Diodes", "symbol is not in its library"),
            ("error", "Diodes", "footprint library file is not in PcbLib\\"),
            ("warning", "Diodes", "library path is outside SchLib\\"),
            ("warning", "Diodes", "LCSC number is not of the form C1234"),
            ("warning", "Diodes", "date is not written as YYYY-MM-DD"),
            ("error", "Diodes", "column 'LCSC_Stock' must hold numbers only"),
            ("error", "Diodes", "row without a footprint reference or path"),
            ("note", "Diodes", "row without a part number at LCSC, Mouser or DigiKey"),
            ("note", "Scratch", "sheet is not one of the database's categories"),
            ("error", "Scratch", "column 'Library Ref' is missing"),
        }
        self.assertLessEqual(expected, set(found))
        self.assertIn("also Resistors row 2", found[("error", "Diodes", "part number is in the database twice")]["examples"][0])
        self.assertEqual(found[("warning", "Diodes", "symbol is not in its library")]["examples"], ["row 4 TEST-R-A: Thermistor"])
        self.assertEqual([finding["level"] for finding in findings], sorted((finding["level"] for finding in findings), key=["error", "warning", "note"].index))

    def test_the_part_is_found_by_its_key_in_any_case(self):
        workbook = write_xlsx(self.root / "find.xlsx", {"Resistors": as_table(OLDER_HEADER, [older_row(self.root, "TEST-R-10K")])})
        tables = libdb.read_tables(workbook)
        self.assertEqual([(sheet, row["_row"]) for sheet, row in libdb.find_key(tables, " test-r-10k ")], [("Resistors", 2)])
        self.assertEqual(libdb.find_key(tables, "TEST-R-1K"), [])
        self.assertEqual(libdb.read_headers(workbook), {"Resistors": OLDER_HEADER})
        summary = libdb.summarise(tables)[0]
        self.assertEqual((summary["sheet"], summary["rows"], summary["with_lcsc_number"], summary["preferred"]), ("Resistors", 1, 0, 0))


# ------------------------------------------------------------------ the DbLib

class DbLibTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.workbook = write_xlsx(self.folder / "Parts.xlsx", {
            "Resistors": as_table(OLDER_HEADER, [older_row(self.folder, "TEST-R-10K")]),
            "Diodes": [list(libdb.STANDARD_COLUMNS)],
        })
        self.dblib = write_dblib(self.folder / "Parts.DbLib", self.workbook)

    def test_every_sheet_becomes_a_table_and_the_connection_is_kept(self):
        before = self.dblib.read_bytes().decode("utf-8")
        result = libdb.sync_dblib(self.dblib)
        self.assertEqual((result["tables"], result["changed"]), (["Resistors", "Diodes"], True))
        text = self.dblib.read_bytes().decode("utf-8")
        self.assertTrue(text.startswith(before.split("[Table1]")[0]))  # the connection settings, untouched
        self.assertNotIn("\n", text.replace("\r\n", ""))                # Altium's line ends throughout
        link = read_dblib(self.dblib)
        self.assertEqual([(table["sheet"], table["enabled"]) for table in link["tables"]], [("Resistors", True), ("Diodes", True)])
        self.assertEqual(link["database_path"], str(self.workbook))
        # Excel also offers the filtered range of a sheet as a table; it is listed, switched off.
        self.assertIn("TableName=Diodes$_xlnm#_FilterDatabase\r\nEnabled=False", text)

    def test_parameters_are_mapped_only_for_columns_a_sheet_has(self):
        libdb.sync_dblib(self.dblib)
        field_map = read_dblib(self.dblib)["field_map"]
        self.assertEqual(field_map["Diodes"]["Comment"], "[Comment]")
        self.assertNotIn("Comment", field_map["Resistors"])  # the older sheet has no such column
        for sheet in ("Resistors", "Diodes"):
            self.assertEqual(field_map[sheet]["Library Ref"], "[Library Ref]")
            self.assertEqual(field_map[sheet]["Footprint Path"], "[Footprint Path]")
            self.assertEqual(field_map[sheet]["PartNumber"], "PartNumber")

    def test_a_second_run_changes_nothing_and_the_first_kept_a_copy(self):
        libdb.sync_dblib(self.dblib)
        copies = list((self.folder / "_backup").glob("Parts_*.DbLib"))
        self.assertEqual(len(copies), 1)
        written = self.dblib.read_bytes()
        self.assertFalse(libdb.sync_dblib(self.dblib)["changed"])
        self.assertEqual(self.dblib.read_bytes(), written)
        self.assertEqual(len(list((self.folder / "_backup").glob("Parts_*.DbLib"))), 1)


# ------------------------------------------------------------------ the workbook

@needs_openpyxl
class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.root = library_folder(Path(tempfile.mkdtemp()) / "Library")
        self.workbook = write_workbook(self.root / "Parts.xlsx", {
            "Resistors": (OLDER_HEADER, [older_row(self.root, "TEST-R-10K", lcsc="C100001"), older_row(self.root, "TEST-R-4K7", value="4.7kΩ")]),
        })

    def test_nothing_reaches_the_file_before_save(self):
        before = self.workbook.read_bytes()
        database = libdb.Database(self.workbook)
        database.ensure_sheet("Diodes")
        database.append("Diodes", {"PartNumber": "TEST-D-1", "Description": "diode"})
        self.assertEqual(self.workbook.read_bytes(), before)
        self.assertEqual(list(libdb.read_tables(self.workbook)), ["Resistors"])

    def test_a_new_sheet_has_the_standard_columns(self):
        database = libdb.Database(self.workbook)
        self.assertTrue(database.ensure_sheet("Diodes"))
        self.assertFalse(database.ensure_sheet("Diodes"))
        self.assertEqual(database.header("Diodes"), list(libdb.STANDARD_COLUMNS))
        with self.assertRaises(libdb.DatabaseError):
            database.ensure_sheet("Power ICs")  # a table name has no space

    def test_rows_are_added_changed_and_removed(self):
        database = libdb.Database(self.workbook)
        number = database.append("Resistors", older_row(self.root, "TEST-R-1K", value="1kΩ", lcsc="C100003", LCSC_Stock="1200", LCSC_Price_USD="0.002"))
        self.assertEqual(number, 4)
        database.set("Resistors", 2, {"LCSC_Stock": 250000, "Lifecycle": "normal", "Tolerance": "", "Data_Checked_Date": None})
        self.assertEqual(database.set_column("Resistors", "Mounting_Type", "SMD"), 3)
        self.assertEqual(database.set_column("Resistors", "Manufacturer", ""), 3)
        self.assertEqual(database.set_column("Resistors", "Preferred", "Yes", only_where=lambda row: row["PartNumber"] == "TEST-R-1K"), 1)
        self.assertEqual(database.delete_rows("Resistors", [3]), 1)
        result = database.save()
        rows = libdb.read_tables(self.workbook)["Resistors"]
        self.assertEqual([(row["PartNumber"], row["LCSC_Stock"], row["Mounting_Type"], row["Preferred"]) for row in rows],
                         [("TEST-R-10K", "250000", "SMD", ""), ("TEST-R-1K", "1200", "SMD", "Yes")])
        # An empty value clears a cell that held text.
        self.assertEqual([(row["Tolerance"], row["Data_Checked_Date"], row["Manufacturer"]) for row in rows], [("", "", ""), ("±1%", "2026-01-15", "")])
        self.assertEqual(len(result["changes"]), 5)
        self.assertEqual(database.changes, [])

    def test_numbers_are_stored_as_numbers_and_text_as_text(self):
        database = libdb.Database(self.workbook)
        database.append("Resistors", older_row(self.root, "0805", value="0Ω", Voltage="150", LCSC_Stock="1200", LCSC_Price_USD="0.002", LCSC_MOQ=""))
        database.save()
        sheet = openpyxl.load_workbook(self.workbook)["Resistors"]
        cells = {name: sheet.cell(row=4, column=OLDER_HEADER.index(name) + 1).value for name in ("PartNumber", "Voltage", "LCSC_Stock", "LCSC_Price_USD", "LCSC_MOQ")}
        # A part number that is all digits stays text: the driver would otherwise read the column as numbers.
        self.assertEqual(cells, {"PartNumber": "0805", "Voltage": 150, "LCSC_Stock": 1200, "LCSC_Price_USD": 0.002, "LCSC_MOQ": None})
        self.assertIsInstance(cells["LCSC_Stock"], int)

    def test_a_row_that_does_not_fit_is_refused(self):
        database = libdb.Database(self.workbook)
        with self.assertRaises(libdb.DatabaseError) as failure:
            database.append("Resistors", {"PartNumber": "TEST-R-2K", "Comment": "2k", "Specifications": ""})
        self.assertIn("no column for: Comment", str(failure.exception))
        with self.assertRaises(libdb.DatabaseError):
            database.append("Resistors", {"Description": "a part without a number"})
        with self.assertRaises(libdb.DatabaseError):
            database.set("Resistors", 2, {"Colour": "blue"})

    def test_a_row_is_added_below_the_last_row_that_holds_something(self):
        book = openpyxl.load_workbook(self.workbook)
        book["Resistors"].cell(row=40, column=1).number_format = "0.00"  # formatted, empty rows below the data
        book.save(self.workbook)
        database = libdb.Database(self.workbook)
        self.assertEqual(database.append("Resistors", older_row(self.root, "TEST-R-1K")), 4)

    def test_missing_columns_are_appended_at_the_right(self):
        database = libdb.Database(self.workbook)
        self.assertEqual(database.ensure_columns("Resistors", ["Preferred", "Checked_By", "Reviewed"]), ["Checked_By", "Reviewed"])
        self.assertEqual(database.header("Resistors")[-2:], ["Checked_By", "Reviewed"])
        database.save()
        self.assertEqual(libdb.read_headers(self.workbook)["Resistors"], OLDER_HEADER + ["Checked_By", "Reviewed"])

    def test_save_keeps_a_copy_and_leaves_no_working_file(self):
        original = self.workbook.read_bytes()
        database = libdb.Database(self.workbook)
        database.set("Resistors", 2, {"Preferred": "Yes"})
        result = database.save()
        self.assertEqual(Path(result["backup"]).read_bytes(), original)
        self.assertEqual(Path(result["backup"]).parent, self.root / "_backup")
        self.assertEqual(sorted(path.name for path in self.root.glob("Parts*")), ["Parts.xlsx"])
        database.set("Resistors", 3, {"Preferred": "Yes"})
        database.save(backup=False)  # the same object can save again: it knows the file it wrote
        self.assertEqual([row["Preferred"] for row in libdb.read_tables(self.workbook)["Resistors"]], ["Yes", "Yes"])

    def test_a_workbook_changed_meanwhile_is_not_overwritten(self):
        database = libdb.Database(self.workbook)
        database.set("Resistors", 2, {"Preferred": "Yes"})
        other = libdb.Database(self.workbook)
        other.set("Resistors", 3, {"Preferred": "Yes"})
        other.save()
        changed_by_other = self.workbook.read_bytes()
        with self.assertRaises(libdb.DatabaseError) as failure:
            database.save()
        self.assertIn("changed by someone else", str(failure.exception))
        self.assertEqual(self.workbook.read_bytes(), changed_by_other)

    @unittest.skipUnless(ON_WINDOWS, "the Restart Manager is a Windows service")
    def test_a_workbook_open_in_another_program_is_not_overwritten(self):
        database = libdb.Database(self.workbook)
        database.set("Resistors", 2, {"Preferred": "Yes"})
        before = self.workbook.read_bytes()
        with open(self.workbook, "rb"):
            with self.assertRaises(libdb.DatabaseError) as failure:
                database.save()
        self.assertIn("is open in", str(failure.exception))
        self.assertEqual(self.workbook.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.root.glob("Parts*")), ["Parts.xlsx"])


# ------------------------------------------------------------------ choosing from the index

class ChoiceOrderTests(unittest.TestCase):
    """``lib find`` lists what the engineer would take first."""

    @classmethod
    def setUpClass(cls):
        folder = Path(tempfile.mkdtemp())
        cls.workspace = folder / "workspace"
        header = ["PartNumber", "Value", "Package", "LCSC_Part_Number", "LCSC_Stock", "LCSC_Price_USD", "Preferred", "Used_In_Designs"]
        rows = [
            ["NO-STOCK-DATA", "10k", "0603", "", "", "", "", ""],
            ["LOW-STOCK", "10k", "0603", "C1", 900, 0.001, "", ""],
            ["HIGH-STOCK-DEAR", "10k", "0603", "C2", 5000000, 0.004, "", ""],
            ["HIGH-STOCK-CHEAP", "10k", "0603", "C3", 5000000, 0.002, "", ""],
            ["MOST-STOCK-DEAREST", "10k", "0603", "C7", 9000000, 0.005, "", ""],
            ["GOOD-STOCK-CHEAPEST", "10k", "0603", "C8", 40000, 0.0005, "", ""],
            ["USED-BEFORE", "10k", "0603", "C4", 20000, 0.003, "", 2],
            ["PREFERRED", "10k", "0603", "C5", 100, 0.01, "Yes", ""],
            ["OTHER-VALUE", "4k7", "0603", "C6", 9000000, 0.001, "Yes", 5],
        ]
        library.build_index(write_xlsx(folder / "Parts.xlsx", {"Resistors": [header] + rows}), cls.workspace)

    def test_preferred_then_used_then_stock_then_price(self):
        result = library.find_parts(self.workspace, table="Resistors", value="10k", where={"Package": "0603"})
        # From 100 000 pieces on, stock is high and the price decides; below that, the better stocked part goes first.
        self.assertEqual([part["PartNumber"] for part in result["parts"]],
                         ["PREFERRED", "USED-BEFORE", "HIGH-STOCK-CHEAP", "HIGH-STOCK-DEAR", "MOST-STOCK-DEAREST",
                          "GOOD-STOCK-CHEAPEST", "LOW-STOCK", "NO-STOCK-DATA"])
        self.assertEqual(result["parts"][2]["LCSC_Stock"], "5000000")

    def test_the_index_names_the_library_it_was_built_from(self):
        source = library.index_source(self.workspace)
        self.assertTrue(source["source"].endswith("Parts.xlsx"))
        self.assertEqual(source["database"], source["source"])


# ------------------------------------------------------------------ a design against the database

class AuditTests(unittest.TestCase):
    @staticmethod
    def placed(designator, key, library_name="Parts.DbLib", kind="dblib", **more):
        component = {"designator": designator, "design_item_id": key, "library": library_name, "library_kind": kind,
                     "lib_ref": "Resistor", "comment_text": key, "parameters": {"PartNumber": key} if kind == "dblib" else {}}
        component.update(more)
        return component

    def setUp(self):
        def row(number, key, **cells):
            record = {"_row": number, "PartNumber": key, "Manufacturer": "YAGEO", "LCSC_Part_Number": "", "LCSC_Stock": "",
                      "LCSC_Price_USD": "", "Lifecycle": "", "Preferred": "", "Used_In_Designs": ""}
            record.update(cells)
            return record

        self.tables = {
            "Resistors": [
                row(2, "TEST-R-10K", LCSC_Part_Number="C100001", LCSC_Stock="9000000", LCSC_Price_USD="0.002", Lifecycle="normal", Used_In_Designs="3"),
                row(3, "TEST-R-4K7", LCSC_Part_Number="C100002", LCSC_Stock="0", LCSC_Price_USD="0.01"),
                row(4, "TEST-R-1K", LCSC_Part_Number="C100003", LCSC_Stock="400", LCSC_Price_USD="0.5", Lifecycle="discontinued"),
                row(5, "TEST-R-2K2", LCSC_Part_Number="C100004"),
            ],
            "Modules": [row(2, "TEST-RADIO-868", Mouser_Part_Number="000-TEST-RADIO")],
        }

    def test_parts_are_counted_by_designator_and_priced(self):
        components = [self.placed("R1", "TEST-R-10K"), self.placed("R2", "TEST-R-10K"), self.placed("R2", "TEST-R-10K"), self.placed("R3", "test-r-4k7")]
        report = libdb.audit_design(components, self.tables, "parts.dblib")
        self.assertEqual((report["components"], report["from_database"], len(report["parts"])), (3, 3, 2))
        ten_k = next(part for part in report["parts"] if part["part_number"] == "TEST-R-10K")
        self.assertEqual((ten_k["quantity"], ten_k["designators"], ten_k["sheet"], ten_k["row"], ten_k["stock"], ten_k["used_in_designs"]),
                         (2, ["R1", "R2"], "Resistors", 2, 9000000.0, 3))
        self.assertEqual((report["priced_parts"], report["cost_usd"]), (2, 0.014))  # 2 x 0.002 + 1 x 0.01

    def test_what_the_stock_rule_speaks_against_is_reported(self):
        components = [self.placed("R1", "TEST-R-10K"), self.placed("R3", "TEST-R-4K7"), self.placed("R4", "TEST-R-1K"),
                      self.placed("R5", "TEST-R-2K2"), self.placed("U1", "TEST-RADIO-868")]
        findings = {(finding["level"], finding["message"]): finding["where"] for finding in libdb.audit_design(components, self.tables, "Parts.DbLib")["findings"]}
        self.assertEqual(findings[("warning", "LCSC has none in stock")], "TEST-R-4K7 (R3), C100002")
        self.assertEqual(findings[("note", "LCSC stock below 1,000")], "TEST-R-1K (R4), C100003: 400")
        self.assertEqual(findings[("warning", "lifecycle at LCSC: discontinued")], "TEST-R-1K (R4)")
        self.assertEqual(findings[("note", "LCSC stock not read yet; run 'lib refresh'")], "TEST-R-2K2 (R5)")
        self.assertEqual(findings[("note", "no LCSC number in the database: bought elsewhere")], "TEST-RADIO-868 (U1)")
        self.assertEqual(len(findings), 5)  # nothing is said about the part with nine million in stock

    def test_parts_that_do_not_come_from_the_database_are_named(self):
        components = [
            self.placed("R1", "TEST-R-10K"),
            self.placed("J1", "HDR-1X4", library_name="Connectors.SchLib", kind="schlib"),
            self.placed("J2", "HDR-1X4", library_name="Connectors.SchLib", kind="schlib"),
            self.placed("R9", "TEST-R-10K", library_name="Old.SchLib", kind="schlib"),
            self.placed("R8", "TEST-R-GONE"),
        ]
        report = libdb.audit_design(components, self.tables, "Parts.DbLib")
        self.assertEqual((report["components"], report["from_database"]), (5, 1))
        self.assertEqual(
            [(finding["message"], finding["where"]) for finding in report["findings"]],
            [
                ("in the database, but placed from another library", "TEST-R-10K (R9), from Old.SchLib"),
                ("not placed from the database library", "HDR-1X4 (J1, J2), from Connectors.SchLib"),
                ("placed from the database library, but its part number is no longer a row of it", "TEST-R-GONE (R8), from Parts.DbLib"),
            ],
        )


# ------------------------------------------------------------------ the command line

def seed_cache(workspace: Path, part: dict) -> None:
    """Keep an LCSC answer as if it had been read today, so that no command goes to LCSC."""
    folder = workspace / "library" / "lcsc"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{part['lcsc']}.json").write_text(json.dumps(part, ensure_ascii=False), encoding="utf-8")


class ReadingCommandTests(unittest.TestCase):
    """Commands that only read: they work without openpyxl."""

    @classmethod
    def setUpClass(cls):
        cls.root = library_folder(Path(tempfile.mkdtemp()) / "Library")
        rows = [older_row(cls.root, "TEST-R-10K", lcsc="C100001", LCSC_Stock=250000), older_row(cls.root, "TEST-R-4K7", value="4.7kΩ", lcsc="C100002", LCSC_Stock=0)]
        cls.workbook = write_xlsx(cls.root / "Parts.xlsx", {"Resistors": as_table(OLDER_HEADER, rows), "Power_ICs": [list(libdb.STANDARD_COLUMNS)]})
        cls.dblib = write_dblib(cls.root / "Parts.DbLib", cls.workbook, tables=("Resistors", "Power_ICs"))
        cls.workspace = cls.root.parent / "workspace"
        cls.common = ["--workspace", str(cls.workspace), "--dblib", str(cls.dblib)]
        seed_cache(cls.workspace, product(code="C200001", model="TEST-LDO-33", brand="UMW", package="SOT-223", parent="Power Management (PMIC)",
                                           category="Voltage Regulators - Linear, Low Drop Out (LDO) Regulators", stock=120000))
        seed_cache(cls.workspace, product(code="C100009", model="TEST-R-1K", parameters={**RESISTOR_PARAMETERS, "Resistance": "1kΩ"}))

    def test_check_lists_the_sheets_and_passes(self):
        code, output, errors = run("lib", "check", *self.common)
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("Resistors               2 parts,     2 with an LCSC number,     1 in stock at LCSC", output)
        self.assertIn("No findings.", output)

    def test_check_fails_when_a_sheet_is_not_offered_by_the_dblib(self):
        dblib = write_dblib(self.root / "Half.DbLib", self.workbook, tables=("Resistors",))
        code, output, _errors = run("lib", "check", "--workspace", str(self.workspace), "--dblib", str(dblib))
        self.assertEqual(code, 1)
        self.assertIn("error   Power_ICs: sheet is not a table of the DbLib; run 'lib sync-dblib'", output)

    def test_the_library_is_named_once_and_remembered(self):
        workspace = self.root.parent / "second-workspace"
        code, _output, errors = run("lib", "check", "--workspace", str(workspace))
        self.assertEqual(code, 2)
        self.assertIn("lib index <file.DbLib>", errors)
        self.assertEqual(run("lib", "index", str(self.dblib), "--workspace", str(workspace))[0], 0)
        self.assertEqual(run("lib", "check", "--workspace", str(workspace))[0], 0)

    def test_models_are_listed_with_their_folder(self):
        code, output, _errors = run("lib", "models", "lm1117", *self.common)
        self.assertEqual(code, 0)
        self.assertIn("symbol    LM1117", output)
        self.assertIn("SchLib\\Regulator.SchLib", output)
        code, output, _errors = run("lib", "models", "sot", "--kind", "footprint", "--json", *self.common)
        self.assertEqual(json.loads(output), [{"kind": "footprint", "library": "PCBlib.PcbLib", "name": "SOT-223"}])
        self.assertEqual(run("lib", "models", "bga", *self.common)[0], 1)

    def test_a_dry_run_shows_the_row_and_writes_nothing(self):
        before = self.workbook.read_bytes()
        code, output, errors = run("lib", "add", "--lcsc", "C200001", "--symbol", "LM1117", "--symbol-library", "Regulator.SchLib",
                                   "--footprint", "SOT-223", "--dry-run", *self.common)
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("Would add to sheet Power_ICs:", output)
        self.assertIn("PartNumber: TEST-LDO-33", output)
        self.assertIn("LCSC_Stock: 120000", output)
        self.assertEqual(self.workbook.read_bytes(), before)

    def test_a_dry_run_on_an_older_sheet_says_what_has_no_column(self):
        code, output, _errors = run("lib", "add", "--lcsc", "C100009", "--symbol", "Resistor", "--symbol-library", "Schematic.SchLib",
                                    "--footprint", "0603_R", "--dry-run", *self.common)
        self.assertEqual(code, 0)
        self.assertIn("Would add to sheet Resistors:", output)
        self.assertIn("Voltage: 75\n", output)   # volts as a plain number, as the sheet's own rows have them
        self.assertIn("Sheet Resistors has no column for: Comment, Specifications", output)

    def test_what_cannot_be_added_is_refused_with_the_reason(self):
        add = ["lib", "add", "--symbol", "Resistor", "--symbol-library", "Schematic.SchLib", "--footprint", "0603_R", "--dry-run", *self.common]
        cases = [
            (["--lcsc", "C100009", "--symbol", "Thermistor"], "symbol 'Thermistor' is not in SchLib\\Schematic.SchLib"),
            (["--lcsc", "C100009", "--footprint", "0603_X"], "no library in PcbLib\\ has a footprint '0603_X'"),
            (["--lcsc", "C100009", "--footprint", "SOT-223", "--footprint-library", "Other.PcbLib"], "footprint 'SOT-223' is not in PcbLib\\Other.PcbLib"),
            (["--lcsc", "C100009", "--sheet", "Widgets"], "no sheet for"),
            (["--lcsc", "C100009", "--part-number", "TEST-R-2K"], "C100009 is TEST-R-1K at LCSC, not TEST-R-2K"),
            (["--part-number", "TEST-R-10K", "--sheet", "Resistors", "--manufacturer", "X", "--description", "again"], "TEST-R-10K is already in the database: sheet Resistors, row 2"),
            (["--part-number", "TEST-NEW"], "--sheet, --manufacturer, --description missing"),
        ]
        for extra, message in cases:
            code, _output, errors = run(*add, *extra)
            self.assertEqual(code, 1, extra)
            self.assertIn(message, errors, extra)

    def test_an_agent_reads_the_library_over_mcp_and_cannot_change_it(self):
        workspace = self.root.parent / "mcp-workspace"
        run("lib", "index", str(self.dblib), "--workspace", str(workspace))
        names = [tool["name"] for tool in mcp_server.TOOLS]
        for name in ("library_find", "library_models", "library_search", "library_check", "library_audit"):
            self.assertIn(name, names)
        self.assertFalse([name for name in names if any(word in name for word in ("add", "set", "prefer", "refresh", "sync"))])

        models = mcp_server.call_tool("library_models", {"query": "sot", "kind": "footprint"}, workspace)
        self.assertFalse(models["isError"])
        self.assertIn("SOT-223", models["content"][0]["text"])
        nothing = mcp_server.call_tool("library_models", {"query": "bga"}, workspace)
        self.assertFalse(nothing["isError"])  # "none found" is an answer
        self.assertIn("No symbol or footprint", nothing["content"][0]["text"])
        checked = mcp_server.call_tool("library_check", {}, workspace)
        self.assertFalse(checked["isError"])
        self.assertIn("No findings.", checked["content"][0]["text"])

        sheet = SheetBuilder()
        sheet.component("R1", "Resistor", "Parts.DbLib", "10k", parameters={"PartNumber": "TEST-R-4K7"}, design_item_id="TEST-R-4K7", db_table="Resistors$")
        design = sheet.write(self.root.parent / "McpDesign" / "Node.SchDoc")
        audit = mcp_server.call_tool("library_audit", {"target": str(design), "min_stock": 50}, workspace)
        self.assertFalse(audit["isError"])  # a warning is a result of the audit, not a failure of the tool
        self.assertIn("warning LCSC has none in stock: TEST-R-4K7 (R1), C100002", audit["content"][0]["text"])
        self.assertTrue(mcp_server.call_tool("library_audit", {}, workspace)["isError"])
        self.assertTrue(mcp_server.call_tool("library_check", {}, self.root.parent / "empty-workspace")["isError"])

    def test_search_ranks_what_lcsc_holds_and_marks_what_the_database_has(self):
        answers = {
            "C100001": lcsc_answer(code="C100001", model="TEST-R-10K", stock=250000, prices=((100, 0.002),)),
            "C100005": lcsc_answer(code="C100005", model="TEST-R-10K-B", brand="Shenzhen Nobody Elec", stock=90000000, prices=((100, 0.001),)),
            "C100006": lcsc_answer(code="C100006", model="TEST-R-10K-C", brand="YAGEO", stock=0, prices=((100, 0.0005),)),
        }

        def fetch(url, payload=None, timeout=15.0):
            if payload is not None:
                return search_answer(search_hit("C100006"), search_hit("C100005"), search_hit("C100001", library_type="base"))
            return answers[url.rsplit("=", 1)[-1]]

        workspace = self.root.parent / "search-workspace"
        with mock.patch.object(suppliers, "http_json", fetch):
            code, output, errors = run("lib", "search", "10k", "0603", "--workspace", str(workspace), "--dblib", str(self.dblib),
                                       "--profile", str(self.root.parent / "no-profile.json"))
        self.assertEqual((code, errors), (0, ""))
        listed = [line.split()[0] for line in output.splitlines() if line.startswith("  C")]
        self.assertEqual(listed, ["C100001", "C100005", "C100006"])  # accepted maker in stock, unknown maker, nothing in stock
        self.assertIn("Basic  [in database: Resistors]", output)
        self.assertIn("Shenzhen Nobody El ?", output)
        self.assertTrue((workspace / "library" / "lcsc" / "C100005.json").exists())


@needs_openpyxl
class WritingCommandTests(unittest.TestCase):
    """The library grows: parts are added, corrected, marked and refreshed from the command line."""

    def setUp(self):
        self.root = library_folder(Path(tempfile.mkdtemp()) / "Library")
        rows = [older_row(self.root, "TEST-R-10K", lcsc="C100001"), older_row(self.root, "TEST-R-4K7", value="4.7kΩ", lcsc="C100002")]
        self.workbook = write_workbook(self.root / "Parts.xlsx", {"Resistors": (OLDER_HEADER, rows)})
        self.dblib = write_dblib(self.root / "Parts.DbLib", self.workbook)
        self.workspace = self.root.parent / "workspace"
        self.common = ["--workspace", str(self.workspace), "--dblib", str(self.dblib)]
        seed_cache(self.workspace, product(code="C200001", model="TEST-LDO-33", brand="UMW", package="SOT-223", parent="Power Management (PMIC)",
                                            category="Voltage Regulators - Linear, Low Drop Out (LDO) Regulators", stock=120000))
        seed_cache(self.workspace, product(code="C100009", model="TEST-R-1K", parameters={**RESISTOR_PARAMETERS, "Resistance": "1kΩ"}))
        seed_cache(self.workspace, product(code="C100001", model="TEST-R-10K", stock=9000000, prices=((100, 0.0017),)))
        seed_cache(self.workspace, {"lcsc": "C100002", "missing": True, "checked": TODAY})

    def rows(self, sheet):
        return {row["PartNumber"]: row for row in libdb.read_tables(self.workbook)[sheet]}

    def test_a_part_from_lcsc_gets_its_sheet_its_table_and_its_place_in_the_index(self):
        code, output, errors = run("lib", "add", "--lcsc", "C200001", "--symbol", "LM1117", "--symbol-library", "Regulator.SchLib",
                                   "--footprint", "SOT-223", "--jlcpcb-class", "Basic", "--note", "3.3 V rail", *self.common)
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("TEST-LDO-33 added to sheet Power_ICs, row 2 (C200001, LCSC stock 120,000).", output)
        row = self.rows("Power_ICs")["TEST-LDO-33"]
        self.assertEqual((row["LCSC_Part_Number"], row["LCSC_Stock"], row["JLCPCB_Class"], row["Library Ref"], row["Source_Notes"]),
                         ("C200001", "120000", "Basic", "LM1117", "3.3 V rail"))
        self.assertEqual([table["sheet"] for table in read_dblib(self.dblib)["tables"]], ["Resistors", "Power_ICs"])
        self.assertEqual(read_dblib(self.dblib)["field_map"]["Power_ICs"]["Comment"], "[Comment]")
        self.assertEqual(len(list((self.root / "_backup").glob("Parts_*.xlsx"))), 1)
        found = library.find_parts(self.workspace, text="ldo")
        self.assertEqual([(part["table"], part["PartNumber"]) for part in found["parts"]], [("Power_ICs", "TEST-LDO-33")])
        self.assertNotIn("warning", found)  # the index was rebuilt after the change
        self.assertEqual(run("lib", "check", *self.common)[0], 0)

        code, _output, errors = run("lib", "add", "--lcsc", "C200001", "--symbol", "LM1117", "--symbol-library", "Regulator.SchLib", "--footprint", "SOT-223", *self.common)
        self.assertEqual(code, 1)
        self.assertIn("TEST-LDO-33 is already in the database: sheet Power_ICs, row 2", errors)

    def test_a_resistor_goes_to_the_older_sheet_in_that_sheets_own_columns(self):
        code, output, _errors = run("lib", "add", "--lcsc", "C100009", "--symbol", "Resistor", "--symbol-library", "Schematic.SchLib", "--footprint", "0603_R", *self.common)
        self.assertEqual(code, 0)
        self.assertIn("TEST-R-1K added to sheet Resistors, row 4", output)
        self.assertIn("Sheet Resistors has no column for: Comment, Specifications", output)
        row = self.rows("Resistors")["TEST-R-1K"]
        self.assertEqual((row["Value"], row["Voltage"], row["Power_Rating_W"], row["Tolerance"], row["Component_Type"]), ("1kΩ", "75", "0.1", "±1%", "Resistor"))
        sheet = openpyxl.load_workbook(self.workbook)["Resistors"]
        self.assertEqual(sheet.cell(row=4, column=OLDER_HEADER.index("Voltage") + 1).value, 75)

    def test_a_sheet_that_lacks_a_supply_column_gets_it_with_the_next_part(self):
        book = openpyxl.load_workbook(self.workbook)
        older = [name for name in libdb.STANDARD_COLUMNS if name not in ("LCSC_Stock_Date", "JLCPCB_Class", "Model_Check")]
        book.create_sheet("Power_ICs").append(older)
        book.save(self.workbook)
        code, output, errors = run("lib", "add", "--lcsc", "C200001", "--symbol", "LM1117", "--symbol-library", "Regulator.SchLib",
                                   "--footprint", "SOT-223", "--jlcpcb-class", "Basic", *self.common)
        self.assertEqual((code, errors), (0, ""))
        self.assertNotIn("has no column for", output)
        self.assertEqual(libdb.read_headers(self.workbook)["Power_ICs"], older + ["JLCPCB_Class", "LCSC_Stock_Date", "Model_Check"])
        row = self.rows("Power_ICs")["TEST-LDO-33"]
        self.assertEqual((row["JLCPCB_Class"], row["LCSC_Stock_Date"]), ("Basic", TODAY))

    def test_a_part_lcsc_does_not_list_is_entered_by_hand(self):
        code, output, errors = run(
            "lib", "add", "--part-number", "TEST-RADIO-868", "--sheet", "Modules", "--manufacturer", "HOPERF", "--description", "868 MHz radio module",
            "--package", "SMD-16", "--mouser", "000-TEST-RADIO", "--datasheet", "https://example.com/radio.pdf",
            "--symbol", "TPS5430", "--symbol-library", "Regulator.SchLib", "--footprint", "RF_MODULE_16", *self.common,
        )
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("TEST-RADIO-868 added to sheet Modules, row 2 (entered by hand).", output)
        row = self.rows("Modules")["TEST-RADIO-868"]
        self.assertEqual((row["Supplier"], row["Mouser_Part_Number"], row["LCSC_Part_Number"], row["LCSC_Stock"], row["Datasheet_URL"]),
                         ("Mouser", "000-TEST-RADIO", "", "", "https://example.com/radio.pdf"))
        self.assertIn("Modules", [table["sheet"] for table in read_dblib(self.dblib)["tables"]])

    def test_cells_of_a_part_are_changed_with_care(self):
        code, output, errors = run("lib", "set", "TEST-R-10K", "Mouser_Part_Number=000-TEST-10K", "LCSC_Stock=1200", "Source_Notes=", *self.common)
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("Mouser_Part_Number: '' -> '000-TEST-10K'", output)
        row = self.rows("Resistors")["TEST-R-10K"]
        self.assertEqual((row["Mouser_Part_Number"], row["LCSC_Stock"]), ("000-TEST-10K", "1200"))
        refused = [
            (["TEST-R-10K", "Colour=blue"], "sheet Resistors has no column Colour"),
            (["TEST-R-10K", "LCSC_Stock=plenty"], "column LCSC_Stock holds numbers only"),
            (["TEST-R-10K", "PartNumber=TEST-R-4K7"], "TEST-R-4K7 is already in the database"),
            (["TEST-R-10K", "Library Ref=Thermistor"], "symbol is not in its library"),
            (["TEST-R-10K", "LCSC_Part_Number=100001"], "LCSC number is not of the form C1234"),
            (["TEST-R-10K", "Preferred"], "expects Column=value"),
            (["TEST-R-NONE", "Preferred=Yes"], "TEST-R-NONE is not in the database"),
        ]
        before = self.workbook.read_bytes()
        for arguments, message in refused:
            code, _output, errors = run("lib", "set", *arguments, *self.common)
            self.assertEqual(code, 1, arguments)
            self.assertIn(message, errors, arguments)
        self.assertEqual(self.workbook.read_bytes(), before)
        self.assertEqual(run("lib", "set", "TEST-R-10K", "PartNumber=TEST-R-10K-A", "Footprint Ref=0603_C", *self.common)[0], 0)
        self.assertEqual(self.rows("Resistors")["TEST-R-10K-A"]["Footprint Ref"], "0603_C")

    def test_the_engineers_mark_is_set_and_taken_back(self):
        self.assertEqual(run("lib", "prefer", "test-r-4k7", *self.common)[0], 0)
        self.assertEqual(self.rows("Resistors")["TEST-R-4K7"]["Preferred"], "Yes")
        self.assertEqual(library.find_parts(self.workspace, table="Resistors")["parts"][0]["PartNumber"], "TEST-R-4K7")
        self.assertEqual(run("lib", "prefer", "TEST-R-4K7", "--off", *self.common)[0], 0)
        self.assertEqual(self.rows("Resistors")["TEST-R-4K7"]["Preferred"], "")
        code, _output, errors = run("lib", "prefer", "TEST-R-NONE", *self.common)
        self.assertEqual(code, 1)
        self.assertIn("TEST-R-NONE is not in the database", errors)

    def test_refresh_writes_what_lcsc_said_and_marks_what_lcsc_dropped(self):
        code, output, errors = run("lib", "refresh", "--max", "0", *self.common)
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("2 of 2 parts have LCSC data (0 read now, 0 failed).", output)
        rows = self.rows("Resistors")
        self.assertEqual((rows["TEST-R-10K"]["LCSC_Stock"], rows["TEST-R-10K"]["LCSC_Price_USD"], rows["TEST-R-10K"]["LCSC_Price_Qty"], rows["TEST-R-10K"]["Lifecycle"]),
                         ("9000000", "0.0017", "100", "normal"))
        self.assertEqual((rows["TEST-R-4K7"]["LCSC_Stock"], rows["TEST-R-4K7"]["Lifecycle"]), ("0", "not listed by LCSC"))
        self.assertEqual((rows["TEST-R-10K"]["LCSC_Stock_Date"], rows["TEST-R-4K7"]["LCSC_Stock_Date"]), (TODAY, TODAY))
        self.assertEqual((rows["TEST-R-10K"]["Description"], rows["TEST-R-10K"]["Manufacturer"]), ("10kΩ resistor", "UNI-ROYAL"))  # nothing else is touched

    def test_fetch_only_leaves_the_workbook_alone(self):
        before = self.workbook.read_bytes()
        code, output, _errors = run("lib", "refresh", "--max", "0", "--fetch-only", "--sheet", "Resistors", "--where", "Package=0603", *self.common)
        self.assertEqual(code, 0)
        self.assertIn("2 of 2 parts have LCSC data", output)
        self.assertEqual(self.workbook.read_bytes(), before)
        self.assertEqual(run("lib", "refresh", "--sheet", "Widgets", *self.common)[0], 2)

    def test_rows_without_an_lcsc_number_are_linked_by_their_exact_part_number(self):
        database = libdb.Database(self.workbook)
        for key in ("TEST-R-2K2", "TEST-R-3K3", "TEST-R-5K6", "TEST-R-10K-COPY"):
            database.append("Resistors", older_row(self.root, key))
        database.save(backup=False)
        asked = []

        def fetch(url, payload=None, timeout=15.0):
            asked.append(payload["keyword"])
            return search_answer(*{
                "TEST-R-2K2": [search_hit("C100020", model="TEST-R-2K2", library_type="base"), search_hit("C100021", model="TEST-R-2K2-X")],
                "TEST-R-3K3": [search_hit("C100030", model="TEST-R-3K3"), search_hit("C100031", model="TEST-R-3K3")],
                "TEST-R-10K-COPY": [search_hit("C100001", model="TEST-R-10K-COPY")],   # a number another row has
            }.get(payload["keyword"], []))

        with mock.patch.object(suppliers, "http_json", fetch):
            code, output, errors = run("lib", "link-lcsc", *self.common)
            self.assertEqual((code, errors), (0, ""))
            self.assertEqual(sorted(asked), ["TEST-R-10K-COPY", "TEST-R-2K2", "TEST-R-3K3", "TEST-R-5K6"])
            self.assertIn("4 of 4 rows without an LCSC number looked up (4 now, 0 failed): 1 have one LCSC listing, 1 several, 1 none.", output)
            self.assertIn("several listings, choose one with 'lib set': Resistors row 5 TEST-R-3K3: C100030, C100031", output)
            self.assertIn("LCSC number written for 1 rows.", output)
            rows = self.rows("Resistors")
            self.assertEqual((rows["TEST-R-2K2"]["LCSC_Part_Number"], rows["TEST-R-2K2"]["JLCPCB_Class"]), ("C100020", "Basic"))
            self.assertEqual([rows[key]["LCSC_Part_Number"] for key in ("TEST-R-3K3", "TEST-R-5K6", "TEST-R-10K-COPY")], ["", "", ""])
            # The answers are kept: a second run asks nothing again.
            code, output, _errors = run("lib", "link-lcsc", *self.common)
            self.assertEqual(len(asked), 4)
            self.assertIn("3 of 3 rows without an LCSC number looked up (0 now, 0 failed): 0 have one LCSC listing, 1 several, 1 none.", output)

    def test_sync_dblib_offers_a_sheet_added_in_excel(self):
        book = openpyxl.load_workbook(self.workbook)
        book.create_sheet("Sensors").append(list(libdb.STANDARD_COLUMNS))
        book.save(self.workbook)
        self.assertEqual(run("lib", "check", *self.common)[0], 1)
        code, output, _errors = run("lib", "sync-dblib", *self.common)
        self.assertEqual(code, 0)
        self.assertIn("Parts.DbLib lists 2 tables: Resistors, Sensors", output)
        self.assertEqual(run("lib", "check", *self.common)[0], 0)
        self.assertIn("(no change)", run("lib", "sync-dblib", *self.common)[1])

    def test_a_design_is_audited_and_counted_once(self):
        run("lib", "refresh", "--max", "0", *self.common)
        sheet = SheetBuilder()
        for designator, key in (("R1", "TEST-R-10K"), ("R2", "TEST-R-10K"), ("R3", "TEST-R-4K7")):
            sheet.component(designator, "Resistor", "Parts.DbLib", "10k", parameters={"PartNumber": key}, design_item_id=key, db_table="Resistors$")
        sheet.component("J1", "Header 4", "Connectors.SchLib", "HDR-1X4")
        design = sheet.write(self.root.parent / "Design" / "Node.SchDoc")

        code, output, errors = run("lib", "audit", str(design), *self.common)
        self.assertEqual((code, errors), (1, ""))  # warnings: a part without stock, a part from another library
        self.assertIn("Node: 4 components on 1 sheet(s); 3 placed from Parts.DbLib, 2 different parts.", output)
        self.assertIn("warning LCSC has none in stock: TEST-R-4K7 (R3), C100002", output)
        self.assertIn("warning lifecycle at LCSC: not listed by LCSC: TEST-R-4K7 (R3)", output)
        self.assertIn("warning not placed from the database library: Header 4 (J1), from Connectors.SchLib", output)
        self.assertIn("0.0034 USD for 1 of 2 parts with a price", output)
        self.assertEqual(self.rows("Resistors")["TEST-R-10K"]["Used_In_Designs"], "")

        code, output, _errors = run("lib", "audit", str(design), "--count", *self.common)
        self.assertIn("Used_In_Designs raised for 2 part(s).", output)
        self.assertEqual([self.rows("Resistors")[key]["Used_In_Designs"] for key in ("TEST-R-10K", "TEST-R-4K7")], ["1", "1"])
        code, output, _errors = run("lib", "audit", str(design), "--count", *self.common)
        self.assertIn("Every part of this design was counted before.", output)
        self.assertEqual(self.rows("Resistors")["TEST-R-10K"]["Used_In_Designs"], "1")
        self.assertEqual(run("lib", "audit", str(design), "--count", "--design", "Node rev B", *self.common)[0], 1)
        self.assertEqual(self.rows("Resistors")["TEST-R-10K"]["Used_In_Designs"], "2")


if __name__ == "__main__":
    unittest.main()
