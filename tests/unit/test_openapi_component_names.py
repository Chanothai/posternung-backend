"""ชื่อ component ใน `openapi.json` ต้องไม่มี `__` (INF-46 M-1)

`__` โผล่เมื่อ Pydantic สองคลาสชื่อซ้ำกัน (เช่น `app.models.enums.OrderStatus` กับ
`app.schemas.order.OrderStatus`) — FastAPI ต่อชื่อเต็มของโมดูลให้ ซึ่งไม่ตรงกับ `OrderStatus` ในสัญญา
schema ต้อง import enum จาก `app.schemas.*` เสมอ (ดู docstring ของ `app/schemas/order.py`)
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_no_component_name_carries_a_module_path() -> None:
    schemas = json.loads((ROOT / "openapi.json").read_text("utf-8"))["components"][
        "schemas"
    ]
    assert len(schemas) > 20  # โหลดผิดไฟล์ = ว่าง = ผ่านเงียบ
    assert [name for name in schemas if "__" in name] == []


def test_order_payment_response_references_the_shared_order_status_component() -> None:
    schemas = json.loads((ROOT / "openapi.json").read_text("utf-8"))["components"][
        "schemas"
    ]
    ref = schemas["OrderPaymentResponse"]["properties"]["status"]["$ref"]
    assert ref == "#/components/schemas/OrderStatus"
