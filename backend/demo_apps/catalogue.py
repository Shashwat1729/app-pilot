"""Product Catalogue: search by category, specs, stock, compare."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from demo_apps.common import Renderer

BASE = "/demo/catalogue"
PRODUCTS: list[dict[str, Any]] = [
    {"id": 1, "name": "AeroBook 14", "category": "Laptops", "price": 899.0, "stock": "In stock", "description": "Light 14-inch laptop for travel.", "specs": {"CPU": "8-core", "RAM": "16 GB", "Storage": "512 GB SSD", "Weight": "1.2 kg"}},
    {"id": 2, "name": "AeroBook 16 Pro", "category": "Laptops", "price": 1499.0, "stock": "In stock", "description": "Creator laptop with 16-inch display.", "specs": {"CPU": "12-core", "RAM": "32 GB", "Storage": "1 TB SSD", "Weight": "1.9 kg"}},
    {"id": 3, "name": "Nimbus Student", "category": "Laptops", "price": 549.0, "stock": "Low stock", "description": "Budget laptop for study.", "specs": {"CPU": "4-core", "RAM": "8 GB", "Storage": "256 GB SSD", "Weight": "1.5 kg"}},
    {"id": 4, "name": "Quantum Ultra", "category": "Laptops", "price": 2199.0, "stock": "Out of stock", "description": "Flagship workstation.", "specs": {"CPU": "16-core", "RAM": "64 GB", "Storage": "2 TB SSD", "Weight": "2.3 kg"}},
    {"id": 5, "name": "PulseBuds", "category": "Audio", "price": 79.0, "stock": "In stock", "description": "Wireless earbuds.", "specs": {"Battery": "24 h", "Noise cancelling": "No", "Weight": "5 g"}},
    {"id": 6, "name": "StudioCans X", "category": "Audio", "price": 249.0, "stock": "In stock", "description": "Over-ear studio headphones.", "specs": {"Battery": "40 h", "Noise cancelling": "Yes", "Weight": "290 g"}},
    {"id": 7, "name": "EchoBar", "category": "Audio", "price": 159.0, "stock": "Low stock", "description": "Compact soundbar.", "specs": {"Battery": "n/a", "Noise cancelling": "n/a", "Weight": "1.1 kg"}},
    {"id": 8, "name": "ViewPro 27", "category": "Monitors", "price": 329.0, "stock": "In stock", "description": "27-inch 4K monitor.", "specs": {"Resolution": "3840x2160", "Refresh": "60 Hz", "Panel": "IPS"}},
    {"id": 9, "name": "ViewFast 24", "category": "Monitors", "price": 219.0, "stock": "In stock", "description": "24-inch gaming monitor.", "specs": {"Resolution": "1920x1080", "Refresh": "165 Hz", "Panel": "VA"}},
    {"id": 10, "name": "ViewWide 34", "category": "Monitors", "price": 599.0, "stock": "Out of stock", "description": "Ultrawide monitor.", "specs": {"Resolution": "3440x1440", "Refresh": "100 Hz", "Panel": "IPS"}},
]
CATEGORIES = sorted({p["category"] for p in PRODUCTS})
PAGES = {
    "home.html": """<form method="get" action="{{ base }}/search" class="card row" role="search"><div><label for="category">Category</label>
<select id="category" name="category"><option value="">All</option>{% for c in cats %}<option>{{ c }}</option>{% endfor %}</select></div>
<div><label for="max">Max price</label><input id="max" name="max_price" type="number"></div><button>Search products</button></form>""",
    "list.html": """<table data-testid="product-table"><thead><tr><th>Name</th><th>Category</th><th>Price</th><th>Stock</th></tr></thead><tbody>
{% for p in rows %}<tr><td><a href="{{ base }}/products/{{ p.id }}">{{ p.name }}</a></td><td>{{ p.category }}</td><td>${{ '%.2f'|format(p.price) }}</td><td>{{ p.stock }}</td></tr>{% else %}<tr><td colspan="4">No products.</td></tr>{% endfor %}</tbody></table>""",
    "product.html": """<div class="card"><p data-testid="product-price" class="price">${{ '%.2f'|format(p.price) }}</p><p>Stock: <span data-testid="product-stock">{{ p.stock }}</span></p>
<p data-testid="product-description">{{ p.description }}</p></div><table data-testid="specs"><thead><tr><th>Spec</th><th>Value</th></tr></thead><tbody>
{% for k,v in p.specs.items() %}<tr><td>{{ k }}</td><td>{{ v }}</td></tr>{% endfor %}</tbody></table>""",
    "compare.html": """<table data-testid="compare"><thead><tr><th>Attribute</th>{% for p in ps %}<th>{{ p.name }}</th>{% endfor %}</tr></thead><tbody>
<tr><td>Price</td>{% for p in ps %}<td>${{ '%.2f'|format(p.price) }}</td>{% endfor %}</tr>{% for k in keys %}<tr><td>{{ k }}</td>{% for p in ps %}<td>{{ p.specs.get(k,'—') }}</td>{% endfor %}</tr>{% endfor %}</tbody></table>""",
}
R = Renderer("Product Catalogue", BASE, [("/", "Home"), ("/search", "All products")], PAGES)
router = APIRouter(prefix=BASE)


@router.get("/", response_class=HTMLResponse)
def home() -> HTMLResponse:
    return R.render("home.html", "Catalogue", cats=CATEGORIES)


@router.get("/search", response_class=HTMLResponse)
def search(category: str = "", max_price: str = "") -> HTMLResponse:
    rows = [p for p in PRODUCTS if (not category or p["category"] == category)
            and (not max_price or p["price"] <= float(max_price))]
    return R.render("list.html", "Products", rows=rows)


@router.get("/products/{pid}", response_class=HTMLResponse)
def product(pid: int) -> HTMLResponse:
    p = next((x for x in PRODUCTS if x["id"] == pid), None)
    if not p:
        return HTMLResponse("not found", status_code=404)
    return R.render("product.html", p["name"], p=p)


@router.get("/compare", response_class=HTMLResponse)
def compare(ids: str) -> HTMLResponse:
    ps = [p for p in PRODUCTS if str(p["id"]) in ids.split(",")]
    keys = sorted({k for p in ps for k in p["specs"]})
    return R.render("compare.html", "Compare products", ps=ps, keys=keys)


@router.get("/__oracle/products")
def oracle() -> list[dict[str, Any]]:
    return PRODUCTS
