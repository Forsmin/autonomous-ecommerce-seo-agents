"""Modular CMS connectors: WordPress / WooCommerce REST API and generic webhook.

Design:
- `fetch_page(target_url)` reads the current product/category/page data.
- `plan_update(page, payload)` returns the HTTP requests that *would* be sent
  (used for DRY_RUN reports without side effects).
- `update_page(page, payload)` performs the real write calls.

Product/category meta title & description are written to the common Yoast SEO
and Rank Math meta keys so the site's SEO plugin picks them up.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from config.logging import log_warning
from config.settings import Settings
from state.graph_state import ImageAsset, PageContext, PlannedRequest, SEOUpdatePayload
from tools.schema_validator import json_ld_types
from tools.text_utils import html_to_text, normalize_persian


class CMSError(RuntimeError):
    """Base CMS error."""


class CMSConfigError(CMSError):
    """Missing or invalid CMS configuration."""


class CMSRequestError(CMSError):
    """The CMS API returned an error or could not be reached."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _to_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def slug_from_url(url: str) -> str:
    """Last path segment of a URL, URL-decoded (Persian slugs stay intact)."""
    path = unquote(urlparse(url).path).strip("/")
    if not path:
        return ""
    return path.rsplit("/", 1)[-1]


def _numeric_id_from_url(url: str) -> Optional[int]:
    query = parse_qs(urlparse(url).query)
    for key in ("p", "product_id", "page_id", "post", "cat"):
        values = query.get(key) or []
        if values and values[0].isdigit():
            return int(values[0])
    return None


def _extract_meta(meta_data: Any) -> tuple[Optional[str], Optional[str], Optional[dict[str, Any]]]:
    """Read SEO meta values from WooCommerce `meta_data` list or WP `meta` dict."""
    title: Optional[str] = None
    description: Optional[str] = None
    schema: Optional[dict[str, Any]] = None

    if isinstance(meta_data, list):
        mapping: dict[str, Any] = {}
        for item in meta_data:
            if isinstance(item, dict) and item.get("key"):
                mapping[str(item["key"])] = item.get("value")
    elif isinstance(meta_data, dict):
        mapping = meta_data
    else:
        return None, None, None

    for key in ("_yoast_wpseo_title", "rank_math_title"):
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            title = normalize_persian(value)
            break
    for key in ("_yoast_wpseo_metadesc", "rank_math_description"):
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            description = normalize_persian(value)
            break

    raw_schema = mapping.get("_fashionpoosh_jsonld")
    if isinstance(raw_schema, dict):
        schema = raw_schema
    elif isinstance(raw_schema, str) and raw_schema.strip().startswith("{"):
        try:
            parsed = json.loads(raw_schema)
            if isinstance(parsed, dict):
                schema = parsed
        except Exception:
            schema = None
    return title, description, schema


def _seo_meta_dict(payload: SEOUpdatePayload) -> dict[str, str]:
    marketplace_title = (getattr(payload, "marketplace_title", "") or "").strip()
    seo_meta = {
        "keyword": payload.keyword,
        "audit_score": payload.audit_score,
        "revision_count": payload.revision_count,
        "image_alts": [item.model_dump() for item in payload.image_alts],
        "internal_links": [item.model_dump() for item in payload.internal_links],
        "marketplace_title": marketplace_title,
        "generated_at": payload.generated_at,
    }
    meta = {
        "_yoast_wpseo_title": payload.meta_title,
        "_yoast_wpseo_metadesc": payload.meta_description,
        "rank_math_title": payload.meta_title,
        "rank_math_description": payload.meta_description,
        "_yoast_wpseo_focuskw": payload.keyword,
        "rank_math_focus_keyword": payload.keyword,
        "_fashionpoosh_jsonld": json.dumps(payload.json_ld, ensure_ascii=False),
        "_fashionpoosh_seo_meta": json.dumps(seo_meta, ensure_ascii=False),
    }
    if marketplace_title:
        # Torob / Emalls optimized title saved as WooCommerce post meta.
        meta["_fashionpoosh_torob_title"] = marketplace_title
    return meta


def _seo_meta_data_list(payload: SEOUpdatePayload) -> list[dict[str, str]]:
    return [{"key": key, "value": value} for key, value in _seo_meta_dict(payload).items()]


# =============================================================================
# Base class
# =============================================================================
class BaseCMSConnector(ABC):
    backend_name: str = "base"

    def __init__(self, settings: Settings):
        self.settings = settings
        self._client = httpx.Client(timeout=settings.cms_timeout_seconds, follow_redirects=True)
        self._currency_cache: Optional[str] = None

    def close(self) -> None:
        self._client.close()

    @abstractmethod
    def fetch_page(self, target_url: str) -> PageContext:
        """Read the current page/product/category data from the CMS."""

    @abstractmethod
    def plan_update(self, page: PageContext, payload: SEOUpdatePayload) -> list[PlannedRequest]:
        """Describe the write requests without executing them."""

    @abstractmethod
    def update_page(self, page: PageContext, payload: SEOUpdatePayload) -> dict[str, Any]:
        """Execute the write requests and return a response summary."""

    def list_site_pages(self) -> list[PageContext]:
        """List site pages/products/categories for the site knowledge graph & feeds.

        Connectors that can enumerate content override this; the default returns [].
        """
        return []

    # ------------------------------------------------------------ helpers
    def _send(
        self,
        method: str,
        url: str,
        *,
        json_body: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
        auth: Optional[httpx.Auth] = None,
    ) -> httpx.Response:
        req_params = dict(params) if params else {}
        req_auth = auth
        if "/wc/" in url and getattr(self.settings, "woo_consumer_key", None) and getattr(self.settings, "woo_consumer_secret", None):
            req_params.setdefault("consumer_key", self.settings.woo_consumer_key.get_secret_value())
            req_params.setdefault("consumer_secret", self.settings.woo_consumer_secret.get_secret_value())
            req_auth = None
        try:
            response = self._client.request(
                method,
                url,
                json=json_body,
                params=req_params or None,
                auth=req_auth,
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise CMSRequestError(f"خطای شبکه در اتصال به CMS: {exc}") from exc
        if response.status_code < 400 and response.text:
            text = response.text.lstrip()
            if text and text[0] not in ("{", "["):
                cands = [i for i in (text.find("{"), text.find("[")) if i != -1]
                if cands:
                    response._content = text[min(cands):].encode(response.encoding or "utf-8")
        if response.status_code >= 400:
            raise CMSRequestError(self._explain_error(response))
        return response

    @staticmethod
    def _explain_error(response: httpx.Response) -> str:
        body = response.text[:400].replace("\n", " ")
        hint = ""
        if response.status_code in (401, 403):
            hint = " (کلیدهای API یا دسترسی کاربر را بررسی کنید)"
        elif response.status_code == 404:
            hint = " (شناسه یا نامک صفحه پیدا نشد)"
        return f"CMS پاسخ {response.status_code} داد{hint}: {body}"

    def _absorb(self, summary: dict[str, Any], response: httpx.Response, label: str) -> dict[str, Any]:
        try:
            data = response.json()
        except Exception:
            data = {}
        summary[label] = {
            "status_code": response.status_code,
            "id": data.get("id") if isinstance(data, dict) else None,
            "message": data.get("message") if isinstance(data, dict) else None,
        }
        return summary


# =============================================================================
# WordPress REST connector (posts and pages)
# =============================================================================
class WordPressConnector(BaseCMSConnector):
    backend_name = "wordpress"

    def __init__(self, settings: Settings):
        super().__init__(settings)
        if not settings.cms_base_url:
            raise CMSConfigError("برای بک‌اند wordpress باید CMS_BASE_URL تنظیم شود.")
        username = settings.wp_username.strip()
        password = settings.wp_app_password.get_secret_value().strip()
        if not (username and password):
            raise CMSConfigError("برای بک‌اند wordpress باید WP_USERNAME و WP_APP_PASSWORD (Application Password) تنظیم شود.")
        self._wp_auth = httpx.BasicAuth(username, password)

    def _url(self, path: str) -> str:
        return f"{self.settings.cms_base_url}/wp-json/{path.lstrip('/')}"

    def _find(self, endpoint: str, slug: str, numeric_id: Optional[int]) -> Optional[dict[str, Any]]:
        if numeric_id is not None:
            try:
                response = self._send("GET", self._url(f"{endpoint}/{numeric_id}"), params={"context": "edit"}, auth=self._wp_auth)
                data = response.json()
                if isinstance(data, dict) and data.get("id"):
                    return data
            except CMSRequestError:
                return None
        if slug:
            try:
                response = self._send(
                    "GET",
                    self._url(endpoint),
                    params={"slug": slug, "per_page": 1, "context": "edit", "status": "publish,draft,private"},
                    auth=self._wp_auth,
                )
                data = response.json()
                if isinstance(data, list) and data:
                    return data[0]
            except CMSRequestError:
                return None
        return None

    def fetch_page(self, target_url: str) -> PageContext:
        slug = slug_from_url(target_url)
        numeric_id = _numeric_id_from_url(target_url)
        for endpoint, entity in (("wp/v2/pages", "page"), ("wp/v2/posts", "post")):
            obj = self._find(endpoint, slug, numeric_id)
            if obj:
                return self._to_context(obj, entity, target_url)  # type: ignore[arg-type]
        raise CMSRequestError(f"صفحه‌ای با نامک «{slug}» در وردپرس پیدا نشد.")

    def _to_context(self, obj: dict[str, Any], entity: str, target_url: str) -> PageContext:
        title_html = ((obj.get("title") or {}).get("rendered")) or ""
        content_html = ((obj.get("content") or {}).get("rendered")) or ""
        excerpt_html = ((obj.get("excerpt") or {}).get("rendered")) or ""
        meta_title, meta_description, existing_schema = _extract_meta(obj.get("meta"))
        yoast = obj.get("yoast_head_json") or {}
        if isinstance(yoast, dict):
            meta_title = meta_title or (normalize_persian(str(yoast.get("title") or "")) or None)
            meta_description = meta_description or (normalize_persian(str(yoast.get("description") or "")) or None)
        return PageContext(
            url=target_url,
            page_type="page",
            cms_entity=entity,  # type: ignore[arg-type]
            cms_id=int(obj.get("id")) if obj.get("id") else None,
            slug=obj.get("slug"),
            name=normalize_persian(html_to_text(title_html)),
            short_description=normalize_persian(html_to_text(excerpt_html)),
            description_html=content_html,
            meta_title=meta_title,
            meta_description=meta_description,
            existing_schema_types=json_ld_types(existing_schema) if existing_schema else [],
            currency=self.settings.store_currency,
            source="wordpress",
        )

    def _paged_wp_items(self, endpoint: str, max_pages: int = 5, per_page: int = 100) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page_no in range(1, max_pages + 1):
            try:
                response = self._send(
                    "GET",
                    self._url(endpoint),
                    params={
                        "per_page": per_page,
                        "page": page_no,
                        "status": "publish",
                        "_fields": "id,link,title,slug",
                    },
                    auth=self._wp_auth,
                )
                data = response.json()
            except CMSRequestError:
                break
            if not isinstance(data, list) or not data:
                break
            items.extend(item for item in data if isinstance(item, dict) and item.get("id"))
            if len(data) < per_page:
                break
        return items

    def list_site_pages(self) -> list[PageContext]:
        base = self.settings.cms_base_url.rstrip("/")
        pages: list[PageContext] = []
        for endpoint, entity in (("wp/v2/pages", "page"), ("wp/v2/posts", "post")):
            for item in self._paged_wp_items(endpoint):
                link = str(item.get("link") or "").strip()
                if not link:
                    link = f"{base}/{str(item.get('slug') or '')}/"
                pages.append(self._to_context(item, entity, link))  # type: ignore[arg-type]
        return pages

    def plan_update(self, page: PageContext, payload: SEOUpdatePayload) -> list[PlannedRequest]:
        endpoint = "posts" if page.cms_entity == "post" else "pages"
        url = self._url(f"wp/v2/{endpoint}/{page.cms_id if page.cms_id is not None else '{id}'}")
        return [
            PlannedRequest(
                method="POST",
                url=url,
                payload_preview={
                    "content": "<html content، طول: %d نویسه>" % len(payload.content_html),
                    "meta": list(_seo_meta_dict(payload).keys()) + ["(JSON-LD در _fashionpoosh_jsonld)"],
                },
                description="به‌روزرسانی محتوای برگه/نوشته و متای SEO (Yoast/RankMath) و JSON-LD",
            )
        ]

    def update_page(self, page: PageContext, payload: SEOUpdatePayload) -> dict[str, Any]:
        if page.cms_id is None:
            raise CMSRequestError("شناسهٔ وردپرس صفحهٔ هدف مشخص نیست؛ امکان ارسال وجود ندارد.")
        endpoint = "posts" if page.cms_entity == "post" else "pages"
        body = {"content": payload.content_html, "meta": _seo_meta_dict(payload)}
        response = self._send("POST", self._url(f"wp/v2/{endpoint}/{page.cms_id}"), json_body=body, auth=self._wp_auth)
        summary: dict[str, Any] = {
            "entity": page.cms_entity or "page",
            "id": page.cms_id,
            "updated_fields": ["content", "meta"],
        }
        return self._absorb(summary, response, "wordpress_response")


# =============================================================================
# WooCommerce connector (products + product categories) with WP fallback
# =============================================================================
class WooCommerceConnector(BaseCMSConnector):
    backend_name = "woocommerce"

    def __init__(self, settings: Settings):
        super().__init__(settings)
        if not settings.cms_base_url:
            raise CMSConfigError("برای بک‌اند woocommerce باید CMS_BASE_URL تنظیم شود.")
        key = settings.woo_consumer_key.get_secret_value().strip()
        secret = settings.woo_consumer_secret.get_secret_value().strip()
        if not (key and secret):
            raise CMSConfigError("برای بک‌اند woocommerce باید WOO_CONSUMER_KEY و WOO_CONSUMER_SECRET تنظیم شود.")
        self._woo_auth = httpx.BasicAuth(key, secret)
        wp_password = settings.wp_app_password.get_secret_value().strip()
        if settings.wp_username.strip() and wp_password:
            self._wp_auth: Optional[httpx.BasicAuth] = httpx.BasicAuth(settings.wp_username.strip(), wp_password)
        else:
            self._wp_auth = None

    def _url(self, path: str) -> str:
        return f"{self.settings.cms_base_url}/wp-json/{path.lstrip('/')}"

    # ------------------------------------------------------------ currency
    def _store_currency(self) -> str:
        if self._currency_cache:
            return self._currency_cache
        try:
            response = self._send("GET", self._url("wc/v3/settings/general"), auth=self._woo_auth)
            data = response.json()
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("id") == "woocommerce_currency" and item.get("value"):
                        self._currency_cache = str(item["value"])
                        break
        except Exception:
            pass
        if not self._currency_cache:
            self._currency_cache = self.settings.store_currency or "IRR"
        return self._currency_cache

    # -------------------------------------------------------------- fetching
    def _find_woo(self, endpoint: str, slug: str, numeric_id: Optional[int]) -> Optional[dict[str, Any]]:
        if numeric_id is not None:
            try:
                response = self._send("GET", self._url(f"{endpoint}/{numeric_id}"), auth=self._woo_auth)
                data = response.json()
                if isinstance(data, dict) and data.get("id") and not data.get("code"):
                    return data
            except CMSRequestError:
                pass
        if slug:
            try:
                response = self._send("GET", self._url(endpoint), params={"slug": slug, "per_page": 1}, auth=self._woo_auth)
                data = response.json()
                if isinstance(data, list) and data:
                    return data[0]
            except CMSRequestError:
                return None
        return None

    def fetch_page(self, target_url: str) -> PageContext:
        slug = slug_from_url(target_url)
        numeric_id = _numeric_id_from_url(target_url)

        product = self._find_woo("wc/v3/products", slug, numeric_id)
        if product:
            return self._product_to_context(product, target_url)

        category = self._find_woo("wc/v3/products/categories", slug, numeric_id)
        if category:
            return self._category_to_context(category, target_url)

        # WordPress pages/posts fallback (needs application password).
        if self._wp_auth:
            for endpoint, entity in (("wp/v2/pages", "page"), ("wp/v2/posts", "post")):
                if numeric_id is not None:
                    try:
                        response = self._send("GET", self._url(f"{endpoint}/{numeric_id}"), params={"context": "edit"}, auth=self._wp_auth)
                        data = response.json()
                        if isinstance(data, dict) and data.get("id"):
                            return self._wp_to_context(data, entity, target_url)  # type: ignore[arg-type]
                    except CMSRequestError:
                        pass
                if slug:
                    try:
                        response = self._send(
                            "GET",
                            self._url(endpoint),
                            params={"slug": slug, "per_page": 1, "context": "edit", "status": "publish,draft,private"},
                            auth=self._wp_auth,
                        )
                        data = response.json()
                        if isinstance(data, list) and data:
                            return self._wp_to_context(data[0], entity, target_url)  # type: ignore[arg-type]
                    except CMSRequestError:
                        pass

        raise CMSRequestError(
            f"صفحهٔ هدف «{target_url}» در ووکامرس پیدا نشد (نه محصول، نه دسته‌بندی"
            + ("، نه برگه)" if self._wp_auth else "؛ برای برگه‌های وردپرس WP_USERNAME/WP_APP_PASSWORD لازم است)")
        )

    def _product_to_context(self, product: dict[str, Any], target_url: str) -> PageContext:
        meta_title, meta_description, existing_schema = _extract_meta(product.get("meta_data"))
        attributes: dict[str, list[str]] = {}
        for attr in product.get("attributes") or []:
            if not isinstance(attr, dict):
                continue
            name = str(attr.get("name") or "").strip()
            options = [str(option) for option in (attr.get("options") or []) if str(option).strip()]
            if name and options:
                attributes[normalize_persian(name)] = [normalize_persian(option) for option in options]

        images: list[ImageAsset] = []
        for image in product.get("images") or []:
            if not isinstance(image, dict) or not image.get("src"):
                continue
            src = str(image["src"])
            images.append(
                ImageAsset(
                    src=src,
                    alt=normalize_persian(str(image.get("alt") or "")),
                    filename=str(image.get("name") or urlparse(src).path.rsplit("/", 1)[-1]),
                )
            )

        categories = [
            normalize_persian(str(cat.get("name")))
            for cat in (product.get("categories") or [])
            if isinstance(cat, dict) and cat.get("name")
        ]

        return PageContext(
            url=target_url,
            page_type="product",
            cms_entity="product",
            cms_id=int(product["id"]) if product.get("id") else None,
            slug=product.get("slug"),
            name=str(product.get("name") or ""),
            short_description=str(product.get("short_description") or ""),
            description_html=str(product.get("description") or ""),
            price=_to_float(product.get("price")) or _to_float(product.get("sale_price")),
            regular_price=_to_float(product.get("regular_price")),
            currency=self._store_currency(),
            sku=str(product.get("sku")) if product.get("sku") else None,
            categories=categories,
            attributes=attributes,
            images=images,
            meta_title=meta_title,
            meta_description=meta_description,
            existing_schema_types=json_ld_types(existing_schema) if existing_schema else [],
            source="woocommerce",
        )

    def _category_to_context(self, category: dict[str, Any], target_url: str) -> PageContext:
        meta_title, meta_description, existing_schema = _extract_meta(category.get("meta_data"))
        images: list[ImageAsset] = []
        image = category.get("image")
        if isinstance(image, dict) and image.get("src"):
            src = str(image["src"])
            images.append(
                ImageAsset(
                    src=src,
                    alt=normalize_persian(str(image.get("alt") or category.get("name") or "")),
                    filename=str(image.get("name") or urlparse(src).path.rsplit("/", 1)[-1]),
                )
            )
        return PageContext(
            url=target_url,
            page_type="category",
            cms_entity="product_cat",
            cms_id=int(category["id"]) if category.get("id") else None,
            slug=category.get("slug"),
            name=str(category.get("name") or ""),
            description_html=str(category.get("description") or ""),
            currency=self._store_currency(),
            categories=[normalize_persian(str(category.get("name") or ""))] if category.get("name") else [],
            images=images,
            meta_title=meta_title,
            meta_description=meta_description,
            existing_schema_types=json_ld_types(existing_schema) if existing_schema else [],
            source="woocommerce",
        )

    def _wp_to_context(self, obj: dict[str, Any], entity: str, target_url: str) -> PageContext:
        title_html = ((obj.get("title") or {}).get("rendered")) or ""
        content_html = ((obj.get("content") or {}).get("rendered")) or ""
        excerpt_html = ((obj.get("excerpt") or {}).get("rendered")) or ""
        meta_title, meta_description, existing_schema = _extract_meta(obj.get("meta"))
        yoast = obj.get("yoast_head_json") or {}
        if isinstance(yoast, dict):
            meta_title = meta_title or (normalize_persian(str(yoast.get("title") or "")) or None)
            meta_description = meta_description or (normalize_persian(str(yoast.get("description") or "")) or None)
        return PageContext(
            url=target_url,
            page_type="page",
            cms_entity=entity,  # type: ignore[arg-type]
            cms_id=int(obj.get("id")) if obj.get("id") else None,
            slug=obj.get("slug"),
            name=normalize_persian(html_to_text(title_html)),
            short_description=normalize_persian(html_to_text(excerpt_html)),
            description_html=content_html,
            meta_title=meta_title,
            meta_description=meta_description,
            existing_schema_types=json_ld_types(existing_schema) if existing_schema else [],
            currency=self._store_currency(),
            source="wordpress",
        )

    # ------------------------------------------------------ catalog listing
    def _paged_woo(self, endpoint: str, *, per_page: int = 100, max_pages: int = 5, extra: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page_no in range(1, max_pages + 1):
            params: dict[str, Any] = {"per_page": per_page, "page": page_no}
            params.update(extra or {})
            try:
                response = self._send("GET", self._url(endpoint), params=params, auth=self._woo_auth)
                data = response.json()
            except CMSRequestError:
                break
            if not isinstance(data, list) or not data:
                break
            items.extend(item for item in data if isinstance(item, dict) and item.get("id"))
            if len(data) < per_page:
                break
        return items

    def list_products(self, *, per_page: int = 100, max_pages: int = 5) -> list[dict[str, Any]]:
        """Published WooCommerce products (raw API objects, including meta_data and stock)."""
        return self._paged_woo("wc/v3/products", per_page=per_page, max_pages=max_pages, extra={"status": "publish"})

    def list_categories(self, *, per_page: int = 100, max_pages: int = 3) -> list[dict[str, Any]]:
        """WooCommerce product categories (raw API objects)."""
        return self._paged_woo("wc/v3/products/categories", per_page=per_page, max_pages=max_pages)

    def _product_permalink(self, product: dict[str, Any]) -> str:
        permalink = str(product.get("permalink") or "").strip()
        if permalink:
            return permalink
        slug = str(product.get("slug") or "").strip()
        base = (self.settings.cms_base_url or self.settings.site_root).rstrip("/")
        if slug:
            return f"{base}/product/{slug}/"
        return f"{base}/?p={product.get('id', '')}"

    def _category_permalink(self, category: dict[str, Any]) -> str:
        slug = str(category.get("slug") or "").strip()
        base = (self.settings.cms_base_url or self.settings.site_root).rstrip("/")
        if slug:
            return f"{base}/product-category/{slug}/"
        return f"{base}/?cat={category.get('id', '')}"

    def list_site_pages(self) -> list[PageContext]:
        """All products, categories and blog posts for the site knowledge graph."""
        pages: list[PageContext] = []
        try:
            for product in self.list_products():
                pages.append(self._product_to_context(product, self._product_permalink(product)))
        except Exception as exc:
            log_warning(f"دریافت فهرست محصولات برای گراف دانش ناموفق بود: {exc}")
        try:
            for category in self.list_categories():
                pages.append(self._category_to_context(category, self._category_permalink(category)))
        except Exception as exc:
            log_warning(f"دریافت فهرست دسته‌بندی‌ها برای گراف دانش ناموفق بود: {exc}")
        if self._wp_auth:
            try:
                base = (self.settings.cms_base_url or self.settings.site_root).rstrip("/")
                for page_no in range(1, 4):
                    response = self._send(
                        "GET",
                        self._url("wp/v2/posts"),
                        params={
                            "per_page": 100,
                            "page": page_no,
                            "status": "publish",
                            "_fields": "id,link,title,slug",
                        },
                        auth=self._wp_auth,
                    )
                    data = response.json()
                    if not isinstance(data, list) or not data:
                        break
                    for item in data:
                        if not isinstance(item, dict) or not item.get("id"):
                            continue
                        link = str(item.get("link") or "").strip() or f"{base}/{str(item.get('slug') or '')}/"
                        pages.append(self._wp_to_context(item, "post", link))
                    if len(data) < 100:
                        break
            except Exception as exc:
                log_warning(f"دریافت فهرست نوشته‌های وردپرس برای گراف دانش ناموفق بود: {exc}")
        return pages

    # --------------------------------------------------------------- planning
    def plan_update(self, page: PageContext, payload: SEOUpdatePayload) -> list[PlannedRequest]:
        cms_id = page.cms_id if page.cms_id is not None else "{id}"
        requests: list[PlannedRequest] = []

        if page.page_type == "product":
            requests.append(
                PlannedRequest(
                    method="PUT",
                    url=self._url(f"wc/v3/products/{cms_id}"),
                    payload_preview={
                        "description": f"<html content، طول: {len(payload.content_html)} نویسه>",
                        "meta_data": [item["key"] for item in _seo_meta_data_list(payload)],
                    },
                    description="به‌روزرسانی توضیحات محصول، متای SEO (Yoast/RankMath) و JSON-LD",
                )
            )
        elif page.page_type == "category":
            requests.append(
                PlannedRequest(
                    method="PUT",
                    url=self._url(f"wc/v3/products/categories/{cms_id}"),
                    payload_preview={"description": f"<html content، طول: {len(payload.content_html)} نویسه>"},
                    description="به‌روزرسانی توضیحات دسته‌بندی محصول",
                )
            )
            if self._wp_auth:
                requests.append(
                    PlannedRequest(
                        method="POST",
                        url=self._url(f"wp/v2/product_cat/{cms_id}"),
                        payload_preview={
                            "meta": [item["key"] for item in _seo_meta_data_list(payload)],
                            "description": f"<html content، طول: {len(payload.content_html)} نویسه>",
                        },
                        description="به‌روزرسانی متای SEO و JSON-LD دسته‌بندی در وردپرس",
                    )
                )
        else:
            endpoint = "posts" if page.cms_entity == "post" else "pages"
            requests.append(
                PlannedRequest(
                    method="POST",
                    url=self._url(f"wp/v2/{endpoint}/{cms_id}"),
                    payload_preview={
                        "content": f"<html content، طول: {len(payload.content_html)} نویسه>",
                        "meta": [item["key"] for item in _seo_meta_data_list(payload)],
                    },
                    description="به‌روزرسانی محتوای برگه/نوشته و متای SEO و JSON-LD",
                )
            )
        return requests

    # --------------------------------------------------------------- updating
    def update_page(self, page: PageContext, payload: SEOUpdatePayload) -> dict[str, Any]:
        if page.cms_id is None:
            raise CMSRequestError("شناسهٔ CMS صفحهٔ هدف مشخص نیست؛ امکان ارسال وجود ندارد.")

        if page.page_type == "product":
            body = {"description": payload.content_html, "meta_data": _seo_meta_data_list(payload)}
            response = self._send("PUT", self._url(f"wc/v3/products/{page.cms_id}"), json_body=body, auth=self._woo_auth)
            summary: dict[str, Any] = {"entity": "product", "id": page.cms_id, "updated_fields": ["description", "meta_data"]}
            return self._absorb(summary, response, "woocommerce_response")

        if page.page_type == "category":
            response = self._send(
                "PUT",
                self._url(f"wc/v3/products/categories/{page.cms_id}"),
                json_body={"description": payload.content_html},
                auth=self._woo_auth,
            )
            summary = {"entity": "product_cat", "id": page.cms_id, "updated_fields": ["description"]}
            self._absorb(summary, response, "woocommerce_response")
            if self._wp_auth:
                try:
                    wp_response = self._send(
                        "POST",
                        self._url(f"wp/v2/product_cat/{page.cms_id}"),
                        json_body={"description": payload.content_html, "meta": _seo_meta_dict(payload)},
                        auth=self._wp_auth,
                    )
                    self._absorb(summary, wp_response, "wordpress_meta_response")
                    summary["updated_fields"].append("meta")
                except CMSRequestError as exc:
                    summary.setdefault("notes", []).append(f"به‌روزرسانی متای دسته در وردپرس ناموفق بود: {exc}")
            else:
                summary.setdefault("notes", []).append(
                    "برای ذخیرهٔ متا تایتل/دیسکریپشن دسته‌بندی، WP_USERNAME و WP_APP_PASSWORD را تنظیم کنید."
                )
            return summary

        # WordPress page/post
        if not self._wp_auth:
            raise CMSConfigError("برای به‌روزرسانی برگه‌های وردپرس باید WP_USERNAME و WP_APP_PASSWORD تنظیم شود.")
        endpoint = "posts" if page.cms_entity == "post" else "pages"
        body = {"content": payload.content_html, "meta": _seo_meta_dict(payload)}
        response = self._send("POST", self._url(f"wp/v2/{endpoint}/{page.cms_id}"), json_body=body, auth=self._wp_auth)
        summary = {"entity": page.cms_entity or "page", "id": page.cms_id, "updated_fields": ["content", "meta"]}
        return self._absorb(summary, response, "wordpress_response")


# =============================================================================
# Generic webhook connector (write-only)
# =============================================================================
class WebhookConnector(BaseCMSConnector):
    backend_name = "webhook"

    def __init__(self, settings: Settings):
        super().__init__(settings)
        if not settings.cms_webhook_url:
            raise CMSConfigError("برای بک‌اند webhook باید CMS_WEBHOOK_URL تنظیم شود.")

    def fetch_page(self, target_url: str) -> PageContext:
        raise CMSConfigError(
            "بک‌اند webhook فقط نوشتن را پشتیبانی می‌کند؛ اطلاعات صفحه از اسکرپ آدرس هدف یا فایل --page-json خوانده می‌شود."
        )

    def _build_body(self, page: PageContext, payload: SEOUpdatePayload) -> dict[str, Any]:
        return {
            "event": "fashionpoosh.seo_update",
            "action": "update_seo",
            "target_url": page.url,
            "cms_entity": page.cms_entity,
            "cms_id": page.cms_id,
            "payload": {
                "keyword": payload.keyword,
                "meta_title": payload.meta_title,
                "meta_description": payload.meta_description,
                "h1": payload.h1,
                "intro": payload.intro,
                "content_html": payload.content_html,
                "json_ld": payload.json_ld,
                "json_ld_script": payload.json_ld_script,
                "image_alts": [item.model_dump() for item in payload.image_alts],
                "internal_links": [item.model_dump() for item in payload.internal_links],
                "faq": [item.model_dump() for item in payload.faq],
                "audit_score": payload.audit_score,
                "revision_count": payload.revision_count,
                "generated_at": payload.generated_at,
            },
        }

    def plan_update(self, page: PageContext, payload: SEOUpdatePayload) -> list[PlannedRequest]:
        body = self._build_body(page, payload)
        return [
            PlannedRequest(
                method="POST",
                url=self.settings.cms_webhook_url,
                payload_preview={
                    "event": body["event"],
                    "target_url": body["target_url"],
                    "payload_keys": list(body["payload"].keys()),
                },
                description="ارسال بستهٔ به‌روزرسانی SEO به وبهوک عمومی",
            )
        ]

    def update_page(self, page: PageContext, payload: SEOUpdatePayload) -> dict[str, Any]:
        body = self._build_body(page, payload)
        token = self.settings.cms_webhook_token.get_secret_value().strip()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = self._client.post(self.settings.cms_webhook_url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise CMSRequestError(f"خطای شبکه در ارسال به وبهوک: {exc}") from exc
        if response.status_code >= 400:
            raise CMSRequestError(self._explain_error(response))
        return {
            "entity": "webhook",
            "status_code": response.status_code,
            "response_preview": response.text[:500],
            "updated_fields": ["payload"],
        }


# =============================================================================
# Factory
# =============================================================================
def get_connector(settings: Settings) -> Optional[BaseCMSConnector]:
    """Create the connector selected by CMS_BACKEND, or None when disabled."""
    backend = settings.cms_backend
    if backend == "none":
        return None
    if backend == "woocommerce":
        return WooCommerceConnector(settings)
    if backend == "wordpress":
        return WordPressConnector(settings)
    if backend == "webhook":
        return WebhookConnector(settings)
    raise CMSConfigError(f"بک‌اند CMS پشتیبانی‌نشده: {backend}")
