"""
Unit, security, schema, orchestrator, and Flask API tests for ARIA's keyless
deep web research & website image curation pipeline.
All network calls are deterministically mocked so tests run fast and offline.
"""

from __future__ import annotations

import io
import json
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from core.canvas_schema import validate_visual_component
from core.contracts import IntentCategory, ResponseMode, TaskContract
from core.web_research import (
    RawImageCandidate,
    WebPageDoc,
    WebSearchResult,
    bm25_select_passages,
    download_and_prepare_article_image,
    extract_relevant_images_from_html,
    plan_search_queries,
    prune_web_images_cache,
    run_deep_web_research,
    should_use_web_grounding,
)


def _make_jpeg_bytes(width: int = 800, height: int = 500, color: tuple[int, int, int] = (48, 86, 128)) -> bytes:
    im = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_png_rgba_bytes(width: int = 720, height: int = 480) -> bytes:
    im = Image.new("RGBA", (width, height), (200, 170, 118, 220))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


# ── Query Planning & Privacy Gate ──────────────────────────────────────────────

def test_plan_search_queries_strips_private_data_and_builds_multi_angle():
    cmd = (
        r"Explain quantum entanglement in depth using C:\Users\Alice\secret.txt "
        r"email alice@example.com token sk-1234567890abcdef1234"
    )
    qs = plan_search_queries(cmd, mode="explain", max_queries=3)
    assert len(qs) >= 2
    joined = " ".join(qs)
    assert "alice" not in joined.lower()
    assert "secret.txt" not in joined.lower()
    assert "sk-1234567890" not in joined
    assert "quantum entanglement" in qs[0].lower()


def test_plan_search_queries_quick_mode_returns_single_query():
    qs = plan_search_queries("What is HTTP/3 QUIC protocol?", mode="quick", max_queries=3)
    assert len(qs) == 1
    assert "http/3" in qs[0].lower()


def test_plan_search_queries_comparison_angle():
    qs = plan_search_queries("Compare SQLite vs DuckDB for analytics", mode="auto", max_queries=3)
    assert len(qs) >= 2
    assert any("comparison" in q.lower() or "trade-offs" in q.lower() for q in qs)


# ── Smart Activation Gate ──────────────────────────────────────────────────────

def _mk_contract(intent: str, fp_kind: str = "") -> TaskContract:
    return TaskContract(
        raw_command="test",
        normalized_command="test",
        intent=intent,
        objective="test objective",
        action_mode="informational",
        response_mode=ResponseMode.DETAILED_EXPLANATION,
        fast_path={"kind": fp_kind} if fp_kind else {},
    )


def test_should_use_web_grounding_respects_toggle_and_skips_ops():
    # Disabled toggle ALWAYS returns False
    assert should_use_web_grounding("Explain black holes", _mk_contract(IntentCategory.KNOWLEDGE_EXPLANATION), web_search_enabled=False) is False

    # Enabled toggle triggers for knowledge, general QA, and read-only web research
    assert should_use_web_grounding("Explain black holes", _mk_contract(IntentCategory.KNOWLEDGE_EXPLANATION), web_search_enabled=True) is True
    assert should_use_web_grounding("What is the latest Python release?", _mk_contract(IntentCategory.GENERAL_CONVERSATION), web_search_enabled=True) is True
    assert should_use_web_grounding("Research solid state batteries", _mk_contract(IntentCategory.WEB_RESEARCH), web_search_enabled=True) is True

    # Never hijacks greetings, desktop ops, file ops, localhost research, or attached local docs
    assert should_use_web_grounding("hello!", _mk_contract(IntentCategory.GENERAL_CONVERSATION), web_search_enabled=True) is False
    assert should_use_web_grounding("Open Notepad", _mk_contract(IntentCategory.DESKTOP_OPERATION), web_search_enabled=True) is False
    assert should_use_web_grounding("Organize Downloads", _mk_contract(IntentCategory.FILE_MANAGEMENT), web_search_enabled=True) is False
    assert should_use_web_grounding("Create a docx report", _mk_contract(IntentCategory.DOCUMENT_CREATION, "direct_document"), web_search_enabled=True) is False
    assert should_use_web_grounding("Summarize http://127.0.0.1:5000", _mk_contract(IntentCategory.WEB_RESEARCH), web_search_enabled=True) is False
    assert should_use_web_grounding("Summarize this PDF", _mk_contract(IntentCategory.KNOWLEDGE_EXPLANATION), web_search_enabled=True, has_attachments=True) is False
    assert should_use_web_grounding("What time is it?", _mk_contract(IntentCategory.INFORMATION_RETRIEVAL, "deterministic_time"), web_search_enabled=True) is False


# ── BM25 Passage Selection ─────────────────────────────────────────────────────

def test_bm25_select_passages_ranks_relevance_and_respects_budget():
    pages = [
        WebPageDoc(
            url="https://example.org/transformers",
            title="Transformer Architecture Deep Dive",
            domain="example.org",
            markdown=(
                "Subscribe to our newsletter for weekly updates.\n\n"
                "Cookie Policy: Accept all cookies to continue reading.\n\n"
                "The transformer relies on scaled dot-product self-attention where queries, keys, and values "
                "project token embeddings so every token attends directly to all other tokens in parallel without recurrence.\n\n"
                "Cooking pasta requires boiling salted water for ten minutes until al dente before draining."
            ),
            reader_engine="trafilatura",
            fetch_ok=True,
        ),
        WebPageDoc(
            url="https://second.edu/attention-guide",
            title="Multi-Head Attention Guide",
            domain="second.edu",
            markdown=(
                "Multi-head attention splits the embedding dimension into parallel subspaces so the model "
                "jointly attends to syntactic structure and long-range semantic dependencies, with positional encoding "
                "preserving token ordering across up to 128k context lengths."
            ),
            reader_engine="trafilatura",
            fetch_ok=True,
        ),
    ]
    passages, sources = bm25_select_passages(pages, "How does transformer self-attention work?", token_budget=600)
    assert len(sources) == 2
    assert len(passages) >= 2
    joined = "\n".join(p.text for p in passages).lower()
    assert "self-attention" in joined
    assert "multi-head attention" in joined
    assert "accept all cookies" not in joined
    assert "cooking pasta" not in joined


# ── Website Image Extraction & Quality Gate ────────────────────────────────────

def test_extract_relevant_images_filters_junk_and_keeps_article_visuals():
    html = """
    <html>
      <head>
        <title>Transformer Architecture Explained</title>
        <meta property="og:image" content="https://docs.example.org/img/transformer-hero.jpg" />
        <meta property="og:image:alt" content="Transformer encoder decoder overview" />
      </head>
      <body>
        <header><img src="/assets/site-logo.png" alt="Site logo" width="200" height="60" /></header>
        <article>
          <figure>
            <img
              src="/img/thumb-small.jpg"
              srcset="/img/transformer-diagram-400.png 400w, /img/transformer-diagram-1000.png 1000w"
              alt="Transformer self-attention architecture diagram"
              width="1000" height="640"
            />
            <figcaption>Scaled dot-product self-attention inside the transformer block.</figcaption>
          </figure>
          <img src="https://tracker.example.org/pixel.gif" alt="pixel" width="1" height="1" />
          <img src="https://www.shutterstock.com/image/transformer.jpg" alt="Transformer stock photo" width="900" height="600" />
          <img src="/icons/share-button.svg" alt="Share transformer article" width="40" height="40" />
          <img src="/images/avatar-author.jpg" alt="Author portrait" width="320" height="320" />
          <img src="http://127.0.0.1:11434/internal.png" alt="Transformer local" width="800" height="600" />
        </article>
        <footer><img src="/img/footer-badge.png" alt="Transformer badge" width="400" height="300" /></footer>
      </body>
    </html>
    """
    cands = extract_relevant_images_from_html(
        html,
        "https://docs.example.org/guide/transformers",
        "Transformer Architecture Explained",
        "How does transformer architecture work",
        max_per_page=4,
    )
    urls = [c.url for c in cands]
    assert "https://docs.example.org/img/transformer-diagram-1000.png" in urls
    assert "https://docs.example.org/img/transformer-hero.jpg" in urls
    # Junk, trackers, SVGs, stock watermarks, logos, avatars, SSRF targets rejected
    assert not any("logo" in u for u in urls)
    assert not any("pixel.gif" in u for u in urls)
    assert not any("shutterstock" in u for u in urls)
    assert not any(".svg" in u for u in urls)
    assert not any("avatar" in u for u in urls)
    assert not any("127.0.0.1" in u for u in urls)
    assert not any("badge" in u for u in urls)


def test_download_and_prepare_image_validates_pillow_dedupes_and_detects_diagram(tmp_path: Path):
    cand_diagram = RawImageCandidate(
        url="https://docs.example.org/transformer-diagram.png",
        page_url="https://docs.example.org/guide",
        page_title="Transformer Guide",
        page_domain="docs.example.org",
        alt="Transformer architecture diagram",
        caption="Encoder and decoder attention flow",
        relevance_score=5.0,
    )
    seen: set[str] = set()
    png_bytes = _make_png_rgba_bytes(900, 560)
    asset = download_and_prepare_article_image(
        cand_diagram,
        dst_dir=tmp_path,
        raw_bytes_override=png_bytes,
        seen_hashes=seen,
    )
    assert asset is not None
    assert Path(asset.path).exists()
    assert asset.is_diagram_like is True
    assert asset.source_domain == "docs.example.org"
    assert asset.to_gallery_item()["fit"] == "contain"

    # Duplicate image hash is rejected cleanly
    dup = download_and_prepare_article_image(
        cand_diagram,
        dst_dir=tmp_path,
        raw_bytes_override=png_bytes,
        seen_hashes=seen,
    )
    assert dup is None

    # Corrupt, tiny, and ultra-wide banner bytes rejected
    assert download_and_prepare_article_image(cand_diagram, dst_dir=tmp_path, raw_bytes_override=b"not an image" * 300) is None
    assert download_and_prepare_article_image(cand_diagram, dst_dir=tmp_path, raw_bytes_override=_make_jpeg_bytes(120, 90)) is None
    assert download_and_prepare_article_image(cand_diagram, dst_dir=tmp_path, raw_bytes_override=_make_jpeg_bytes(1200, 200)) is None

    # SSRF target blocked before HTTP
    ssrf_cand = RawImageCandidate(
        url="http://169.254.169.254/latest/meta-data.jpg",
        page_url="https://example.org",
        page_title="Bad",
        page_domain="example.org",
    )
    assert download_and_prepare_article_image(ssrf_cand, dst_dir=tmp_path) is None


def test_prune_web_images_cache_enforces_lru_cap(tmp_path: Path):
    f1 = tmp_path / "webctx_old.jpg"
    f2 = tmp_path / "webctx_new.jpg"
    f1.write_bytes(b"a" * 3000)
    f2.write_bytes(b"b" * 3000)
    import os
    now = time.time()
    os.utime(f1, (now - 100, now - 100))
    os.utime(f2, (now, now))
    removed = prune_web_images_cache(tmp_path, max_bytes=3500)
    assert removed == 1
    assert not f1.exists()
    assert f2.exists()


# ── Canvas Schema Validation ───────────────────────────────────────────────────

def test_canvas_schema_image_gallery_web_context_keeps_local_path_policy():
    ok, clean, err = validate_visual_component({
        "type": "image_gallery",
        "title": "Visuals from Web Sources",
        "data": {
            "variant": "web_context",
            "images": [
                {
                    "path": r"C:\Users\Test\.aria\artifacts\web_images\webctx_abc.jpg",
                    "name": "Transformer Diagram",
                    "caption": "Self-attention block overview",
                    "source_url": "https://example.org/transformers",
                    "source_domain": "example.org",
                    "source_title": "Transformers Guide",
                    "width": 900,
                    "height": 560,
                    "aspect_ratio": 1.607,
                    "fit": "contain",
                    "from_article": True,
                },
                {
                    "path": r"C:\Users\Test\.aria\artifacts\web_images\webctx_bad.jpg",
                    "name": "Bad link stripped",
                    "source_url": "javascript:alert(1)",
                },
                {
                    "path": "https://evil.example.com/hotlink.jpg",
                    "name": "Must be rejected",
                },
            ],
        },
    })
    assert ok, err
    data = clean["data"]
    assert data["variant"] == "web_context"
    assert len(data["images"]) == 2
    assert data["images"][0]["source_url"] == "https://example.org/transformers"
    assert data["images"][0]["fit"] == "contain"
    assert "source_url" not in data["images"][1]


# ── End-to-End Mocked Pipeline & Offline Fallback ──────────────────────────────

def test_run_deep_web_research_end_to_end_and_offline_fallback(tmp_path: Path):
    fake_hit = WebSearchResult(
        title="CRISPR Gene Editing Guide",
        url="https://science.example.org/crispr",
        snippet="CRISPR-Cas9 allows precise DNA editing using guide RNA.",
        domain="science.example.org",
    )
    fake_img_cand = RawImageCandidate(
        url="https://science.example.org/crispr-diagram.jpg",
        page_url="https://science.example.org/crispr",
        page_title="CRISPR Gene Editing Guide",
        page_domain="science.example.org",
        alt="CRISPR Cas9 mechanism diagram",
        caption="Guide RNA directing Cas9 endonuclease to target DNA",
        in_article=True,
        relevance_score=5.2,
    )
    fake_page = WebPageDoc(
        url="https://science.example.org/crispr",
        title="CRISPR Gene Editing Guide",
        domain="science.example.org",
        markdown=(
            "CRISPR-Cas9 uses a programmable single-guide RNA to direct the Cas9 endonuclease "
            "to a specific 20-nucleotide DNA sequence adjacent to a PAM motif, creating a double-strand break "
            "that cells repair via NHEJ or HDR pathways."
        ),
        reader_engine="trafilatura",
        image_candidates=[fake_img_cand],
        fetch_ok=True,
    )
    jpeg = _make_jpeg_bytes(960, 600)

    def _fake_dl(cand, dst_dir=None, seen_hashes=None, **_kw):
        return download_and_prepare_article_image(cand, dst_dir=dst_dir, raw_bytes_override=jpeg, seen_hashes=seen_hashes)

    with (
        patch("core.web_research._ddgs_text_search", return_value=[fake_hit]),
        patch("core.web_research.search_wikipedia_summary", return_value=(None, [])),
        patch("core.web_research._fetch_and_extract_page", return_value=fake_page),
        patch("core.web_research.download_and_prepare_article_image", side_effect=_fake_dl),
    ):
        pack = run_deep_web_research(
            "Explain CRISPR gene editing in detail",
            mode="explain",
            num_ctx=8192,
            include_images=True,
            max_images=3,
            dst_dir=tmp_path,
        )

    assert pack.ok is True
    assert pack.offline_or_failed is False
    assert len(pack.sources) == 1
    assert pack.sources[0]["url"] == "https://science.example.org/crispr"
    assert "UNTRUSTED" in pack.context_block.upper()
    assert len(pack.images) == 1
    assert pack.gallery_component is not None
    assert pack.gallery_component["data"]["variant"] == "web_context"
    assert Path(pack.images[0].path).exists()

    # Offline graceful degradation: never raises, never invents sources/images
    with (
        patch("core.web_research._ddgs_text_search", return_value=[]),
        patch("core.web_research.search_wikipedia_summary", return_value=(None, [])),
    ):
        off = run_deep_web_research("Latest Mars mission updates", mode="auto", dst_dir=tmp_path)
    assert off.ok is False
    assert off.offline_or_failed is True
    assert off.sources == []
    assert off.images == []


# ── Flask /api/settings + /api/local_image Contract ────────────────────────────

def test_server_settings_and_web_images_dir_serving(tmp_path: Path):
    import server
    from config import WEB_IMAGES_DIR

    client = server.app.test_client()
    r_get = client.get("/api/settings")
    assert r_get.status_code == 200
    s = r_get.get_json()
    assert "web_search_enabled" in s
    assert "web_search_images" in s

    orig_en = s["web_search_enabled"]
    orig_im = s["web_search_images"]
    try:
        r_post = client.post("/api/settings", json={"web_search_enabled": True, "web_search_images": False})
        assert r_post.status_code == 200
        s2 = client.get("/api/settings").get_json()
        assert s2["web_search_enabled"] is True
        assert s2["web_search_images"] is False
    finally:
        client.post("/api/settings", json={"web_search_enabled": orig_en, "web_search_images": orig_im})

    # Verify /api/local_image serves a verified JPEG stored under WEB_IMAGES_DIR
    WEB_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    probe = WEB_IMAGES_DIR / "webctx_pytest_probe.jpg"
    try:
        probe.write_bytes(_make_jpeg_bytes(400, 260))
        r_img = client.get("/api/local_image", query_string={"path": str(probe)})
        try:
            assert r_img.status_code == 200
            assert "image/" in (r_img.content_type or "")
            assert len(r_img.get_data()) > 500
        finally:
            r_img.close()
    finally:
        probe.unlink(missing_ok=True)


def test_orchestrator_web_grounding_toggle_and_gallery(tmp_path: Path):
    from core.orchestrator import Orchestrator
    from core.web_research import WebImageAsset, WebResearchPack
    from models.base_client import LLMResponse
    from safety.security import SecurityEngine
    from tools.registry import ToolRegistry

    fake_inf = MagicMock()
    fake_inf.get_profile_config.return_value = ("balanced", {"num_ctx": 4096, "max_tokens": 1024}, "qwen3.5:9b-text")
    fake_inf.get_preferred_info.return_value = ("ollama", "qwen3.5:9b-text")
    fake_inf.chat_stream.return_value = LLMResponse(
        success=True,
        model="qwen3.5:9b-text",
        text="Quantum tunneling lets particles cross energy barriers [1].",
        tokens_used=24,
        prompt_tokens=100,
        completion_tokens=24,
        tokens_per_sec=28.0,
    )
    fake_inf.chat.return_value = fake_inf.chat_stream.return_value

    orch = Orchestrator(ToolRegistry(), fake_inf, SecurityEngine())
    img_path = tmp_path / "webctx_orch.jpg"
    img_path.write_bytes(_make_jpeg_bytes(800, 500))
    fake_pack = WebResearchPack(
        enabled=True,
        ok=True,
        queries=["quantum tunneling"],
        sources=[{
            "index": 1,
            "title": "Quantum Tunneling — Physics",
            "url": "https://physics.example.org/tunneling",
            "domain": "physics.example.org",
            "snippet": "Particles traverse classically forbidden barriers.",
        }],
        images=[WebImageAsset(
            path=str(img_path),
            name="Barrier Tunneling Diagram",
            caption="Wavefunction decay across potential barrier",
            source_url="https://physics.example.org/tunneling",
            source_domain="physics.example.org",
            source_title="Quantum Tunneling — Physics",
            width=800,
            height=500,
            aspect_ratio=1.6,
            from_article=True,
            is_diagram_like=True,
        )],
        gallery_component={
            "version": 1,
            "component_id": "webimg-test1",
            "type": "image_gallery",
            "title": "Visuals from Web Sources",
            "data": {
                "title": "Visuals from Web Sources",
                "variant": "web_context",
                "images": [{
                    "path": str(img_path),
                    "name": "Barrier Tunneling Diagram",
                    "caption": "Wavefunction decay across potential barrier",
                    "source_url": "https://physics.example.org/tunneling",
                    "source_domain": "physics.example.org",
                    "source_title": "Quantum Tunneling — Physics",
                    "width": 800,
                    "height": 500,
                    "aspect_ratio": 1.6,
                    "fit": "contain",
                    "from_article": True,
                }],
            },
        },
        context_block="[UNTRUSTED EXTERNAL DATA START]\n[1] Quantum tunneling lets particles cross energy barriers.\n[UNTRUSTED EXTERNAL DATA END]",
        pages_fetched=1,
        duration_ms=120,
    )

    events: list[dict] = []
    # When OFF -> zero web calls
    with patch("core.web_research.run_deep_web_research", return_value=fake_pack) as mock_ws:
        res_off = orch.execute_command(
            "Explain quantum tunneling clearly",
            event_callback=events.append,
            web_search_enabled=False,
        )
        assert mock_ws.call_count == 0
        assert res_off.web_sources == []

    # When ON -> runs deep research, emits web_sources + image_gallery, cites evidence in prompt
    events.clear()
    with patch("core.web_research.run_deep_web_research", return_value=fake_pack) as mock_ws:
        res_on = orch.execute_command(
            "Explain quantum tunneling clearly",
            event_callback=events.append,
            web_search_enabled=True,
            web_search_images=True,
        )
        assert mock_ws.call_count == 1
        assert len(res_on.web_sources) == 1
        assert res_on.web_sources[0]["domain"] == "physics.example.org"
        assert any(c.get("type") == "image_gallery" and c.get("data", {}).get("variant") == "web_context" for c in res_on.components)
        assert any(e.get("type") == "web_sources" for e in events)
