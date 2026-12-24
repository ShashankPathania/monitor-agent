#!/usr/bin/env python3
"""Development-only deterministic state controller for demo-product.html."""

from __future__ import annotations

import argparse
from html import escape
import json
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
DEMO_HTML_PATH = REPO_ROOT / "demo-product.html"

PRODUCT_NAME = "DemoTech Wireless Headphones"
PRODUCT_SKU = "DT-WH-001"
DEFAULT_PRICE = "199.99"
DEFAULT_CURRENCY = "USD"
DEFAULT_AVAILABILITY = "InStock"


def render_demo_product_html(
    *,
    price: str = DEFAULT_PRICE,
    availability: str = DEFAULT_AVAILABILITY,
    currency: str = DEFAULT_CURRENCY,
) -> str:
    """Render deterministic HTML + schema.org Product/Offer JSON-LD for demo-product.html."""
    normalized_avail = "OutOfStock" if availability.lower() in {"outofstock", "out_of_stock", "out of stock"} else "InStock"
    avail_label = "Out of stock" if normalized_avail == "OutOfStock" else "In stock"
    formatted_price = f"{float(price):.2f}"

    json_ld = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": PRODUCT_NAME,
        "sku": PRODUCT_SKU,
        "offers": {
            "@type": "Offer",
            "price": formatted_price,
            "priceCurrency": currency.upper(),
            "availability": f"https://schema.org/{normalized_avail}",
            "url": "http://test-site:9000/demo-product.html",
        },
    }

    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>{escape(PRODUCT_NAME)} ({escape(PRODUCT_SKU)})</title>
    <meta property="og:title" content="{escape(PRODUCT_NAME)}" />
    <script type="application/ld+json">
{json.dumps(json_ld, indent=6)}
    </script>
  </head>
  <body>
    <main>
      <h1>{escape(PRODUCT_NAME)}</h1>
      <p>SKU: <strong>{escape(PRODUCT_SKU)}</strong></p>
      <p>Price: <strong data-testid="product-price">${escape(formatted_price)} {escape(currency.upper())}</strong></p>
      <p>Availability: <strong data-testid="product-availability">{escape(avail_label)}</strong></p>
    </main>
  </body>
</html>
"""


def write_demo_product(
    *,
    price: str = DEFAULT_PRICE,
    availability: str = DEFAULT_AVAILABILITY,
    currency: str = DEFAULT_CURRENCY,
    path: Path = DEMO_HTML_PATH,
) -> Path:
    """Write demo-product.html in-place so Docker bind mounts observe changes immediately."""
    content = render_demo_product_html(price=price, availability=availability, currency=currency)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    return path


def read_demo_product_state(path: Path = DEMO_HTML_PATH) -> dict:
    """Parse current JSON-LD state from demo-product.html."""
    text = path.read_text(encoding="utf-8")
    match = re.search(
        r'<script\s+type="application/ld\+json">\s*(.*?)\s*</script>',
        text,
        re.DOTALL | re.IGNORECASE,
    )
    if not match:
        raise ValueError("JSON-LD block not found in demo-product.html")
    data = json.loads(match.group(1))
    offer = data.get("offers") or {}
    return {
        "name": data.get("name"),
        "sku": data.get("sku"),
        "price": offer.get("price"),
        "currency": offer.get("priceCurrency"),
        "availability": str(offer.get("availability", "")).rsplit("/", 1)[-1],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Control devtest demo-product.html state")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("reset", help="Restore initial state ($199.99 USD, InStock)")
    sub.add_parser("drop", help="Set price to $189.99 USD (InStock)")
    sub.add_parser("out-of-stock", help="Set price to $189.99 USD and OutOfStock")
    sub.add_parser("status", help="Print current demo-product.html state")

    set_cmd = sub.add_parser("set", help="Set explicit price and availability")
    set_cmd.add_argument("--price", default=DEFAULT_PRICE)
    set_cmd.add_argument("--availability", choices=["InStock", "OutOfStock"], default=DEFAULT_AVAILABILITY)

    args = parser.parse_args(argv)
    if args.command == "reset":
        write_demo_product(price=DEFAULT_PRICE, availability=DEFAULT_AVAILABILITY)
    elif args.command == "drop":
        write_demo_product(price="189.99", availability="InStock")
    elif args.command == "out-of-stock":
        write_demo_product(price="189.99", availability="OutOfStock")
    elif args.command == "set":
        write_demo_product(price=args.price, availability=args.availability)
    elif args.command == "status":
        pass

    print(json.dumps(read_demo_product_state(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
