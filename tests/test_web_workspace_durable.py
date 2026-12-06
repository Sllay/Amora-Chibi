"""Durable web notebook contracts, no external network or credentials."""
from __future__ import annotations

import asyncio

import pytest

from amora.storage.database import AmoraDatabase
from amora.web_tools.navigator import WebNavigator, WebFetchError, parse_web_intent, WebIntent
from amora.web_tools.workspace_store import WebWorkspaceStore


def open_page(url):
    if "/denied" in url:
        raise WebFetchError("WEB_HTTP_403")
    return {
        "status": "opened", "url": url,
        "title": "Godot Engine" if "godotengine.org" in url else "Blender",
        "text": "The Godot Engine website contains official developer resources and examples.",
        "fetched_at": "2026-11-20T20:00:00Z", "links": [],
    }


@pytest.fixture
def notebook(tmp_path):
    db = AmoraDatabase(tmp_path / "amora.db")
    db.migrate()
    try:
        yield WebWorkspaceStore(db)
    finally:
        db.close()


@pytest.mark.asyncio
async def test_restart_restores_exact_page_and_context_without_refetching(notebook):
    nav = WebNavigator(fetch_page=open_page, workspace=notebook)
    found = await nav.research("abre https://godotengine.org/", "owner-dm")
    assert found["status"] == "opened"
    visits = notebook.recent("owner-dm")
    assert visits[0]["entries"][0]["url"] == "https://godotengine.org/"
    assert visits[0]["entries"][0]["state"] == "read"
    assert visits[0]["entries"][0]["excerpt"].startswith("The Godot Engine")

    calls = []
    restarted = WebNavigator(fetch_page=open_page, workspace=notebook, search=lambda q:
        calls.append(q) or [{"url": "https://godotengine.org/releases",
                              "title": "Godot Engine release notes", "snippet": "Godot"}])
    searched = await restarted.research("pesquisa de novo e mim manda uma descrição", "owner-dm")
    assert searched["status"] == "opened"
    assert calls == ["Godot Engine"]
    assert "research_notebook" in searched
    assert searched["research_notebook"]["recent_pages"][0]["url"] == "https://godotengine.org/releases"


@pytest.mark.asyncio
async def test_bookmark_by_number_is_durable_and_uses_canonical_verified_url(notebook):
    finder = lambda _: [
        {"url": "https://godotengine.org/article/news", "title": "Godot news",
         "snippet": "Godot Engine"},
        {"url": "https://godotengine.org/article/release", "title": "Godot release",
         "snippet": "Godot Engine"},
    ]
    nav = WebNavigator(fetch_page=open_page, search=finder, workspace=notebook)
    result = await nav.research("pesquise Godot Engine", "owner-dm")
    assert result["status"] == "opened"
    saved = await nav.research("salva o link 2", "owner-dm")
    assert saved["status"] == "saved"
    assert notebook.bookmarks("owner-dm")[0]["url"] == "https://godotengine.org/article/release"
    assert notebook.bookmarks("owner-dm")[0]["excerpt"].startswith("The Godot Engine")
    assert notebook.bookmarks("another-dm") == []
    restarted = WebNavigator(fetch_page=open_page, workspace=notebook)
    listed = await restarted.research("mostra meus links salvos", "owner-dm")
    assert listed["references"][0]["url"] == "https://godotengine.org/article/release"
    assert listed["status"] == "results_only"
    assert (await restarted.research("salva o link 2", "another-dm"))["status"] == "failed"


@pytest.mark.asyncio
async def test_open_three_urls_retains_read_vs_unread_provenance(notebook):
    nav = WebNavigator(fetch_page=open_page, workspace=notebook)
    result = await nav.research(
        "abre https://godotengine.org/ https://godotengine.org/denied "
        "https://www.blender.org/", "owner-dm",
    )
    assert result["action"] == "open_many"
    assert len(result["sources"]) == 2
    assert len(result["references"]) == 3
    entries = notebook.recent("owner-dm")[0]["entries"]
    assert {e["url"] for e in entries} == {
        "https://godotengine.org/", "https://godotengine.org/denied",
        "https://www.blender.org/",
    }
    denied = next(e for e in entries if "/denied" in e["url"])
    assert denied["state"] == "found"
    assert not denied.get("excerpt")


@pytest.mark.asyncio
async def test_history_list_survives_worker_restart_and_includes_real_urls(notebook):
    nav = WebNavigator(fetch_page=open_page, workspace=notebook)
    await nav.research("abre https://godotengine.org/releases", "owner-dm")
    await nav.research("abre https://godotengine.org/learn", "owner-dm")
    new = WebNavigator(fetch_page=open_page, workspace=notebook)
    result = await new.research("mostra histórico de pesquisa", "owner-dm")
    assert result["status"] == "results_only"
    assert {r["url"] for r in result["references"]} == {
        "https://godotengine.org/releases", "https://godotengine.org/learn",
    }


@pytest.mark.asyncio
async def test_continuation_uses_evidence_not_raw_chat_words(notebook):
    queries = []
    nav = WebNavigator(
        fetch_page=open_page, workspace=notebook,
        search=lambda q: queries.append(q) or [{
            "url": "https://godotengine.org/article/news", "title": "Godot news",
            "snippet": "Godot Engine",
        }],
    )
    await nav.research("abre https://godotengine.org", "owner-dm")
    next_result = await nav.research("continue pesquisando", "owner-dm")
    assert next_result["status"] == "opened"
    assert queries == ["Godot Engine"]


@pytest.mark.asyncio
async def test_failed_reads_do_not_create_durable_false_evidence(notebook):
    nav = WebNavigator(fetch_page=open_page, workspace=notebook)
    bad = await nav.research("abre https://godotengine.org/denied", "owner-dm")
    assert bad["status"] == "failed"
    assert notebook.recent("owner-dm") == []


@pytest.mark.asyncio
async def test_screenshot_requests_do_not_persist_capture_authority(notebook):
    before = WebNavigator(fetch_page=open_page, workspace=notebook)
    await before.research("abre https://godotengine.org", "owner-dm")
    restarted = WebNavigator(fetch_page=open_page, workspace=notebook)
    retry = await restarted.research("envie a imagem", "owner-dm")
    assert retry["reason"] == "WEB_SCREENSHOT_NO_PENDING_REQUEST"


def test_parser_for_notebook_avoids_generic_conversation():
    assert parse_web_intent("mostra meus links salvos") == WebIntent("saved_links", "")
    assert parse_web_intent("mostra histórico de pesquisa") == WebIntent("web_history", "")
    assert parse_web_intent("salva o link 2") == WebIntent("pin", "2")
    assert parse_web_intent("salva esse link") == WebIntent("pin", "current")
    assert parse_web_intent("continue pesquisando") == WebIntent("search", "")
    assert parse_web_intent("salva https://godotengine.org/releases") == WebIntent(
        "pin_url", "https://godotengine.org/releases"
    )
    assert parse_web_intent("salva esses links") == WebIntent("pin_results", "")
    assert parse_web_intent("descreve o link 2") == WebIntent("describe_link", "2")
    assert parse_web_intent("Eu salvei a memória dela ontem") is None



@pytest.mark.asyncio
async def test_saved_many_links_and_recovered_read_description_are_real_provenance(notebook):
    finder = lambda _: [
        {"url": "https://godotengine.org/article/a", "title": "Godot Engine A",
         "snippet": "Godot Engine"},
        {"url": "https://godotengine.org/article/b", "title": "Godot Engine B",
         "snippet": "Godot Engine"},
    ]
    nav = WebNavigator(fetch_page=open_page, search=finder, workspace=notebook)
    await nav.research("pesquisa Godot Engine", "owner-dm")
    remembered = await nav.research("descreve o link 2", "owner-dm")
    assert remembered["status"] == "results_only"
    assert remembered["references"][0]["url"] == "https://godotengine.org/article/b"
    assert remembered["stored_evidence"]["state"] == "read"
    assert remembered["stored_evidence"]["excerpt"].startswith("The Godot Engine")
    result = await nav.research("salva esses links", "owner-dm")
    assert result["saved_count"] == 2
    assert len(notebook.bookmarks("owner-dm")) == 2
    assert len(notebook.bookmarks("other-dm")) == 0



@pytest.mark.asyncio
async def test_explicit_user_url_can_be_saved_but_is_not_falsely_marked_read(notebook):
    nav = WebNavigator(fetch_page=lambda u: (_ for _ in ()).throw(
        AssertionError("saving must not open the URL")), workspace=notebook)
    result = await nav.research("salva https://godotengine.org/releases", "owner-dm")
    assert result["status"] == "saved"
    assert notebook.bookmarks("owner-dm")[0]["url"] == "https://godotengine.org/releases"
    assert not notebook.bookmarks("owner-dm")[0].get("excerpt")
    rejected = await nav.research(
        "salva https://example.org/?access_token=secret", "owner-dm"
    )
    assert rejected["status"] == "failed"
    assert len(notebook.bookmarks("owner-dm")) == 1



def test_bookmark_can_gain_verified_excerpt_after_initial_unread_save(notebook):
    session = "owner-dm"
    url = "https://godotengine.org/learn"
    assert notebook.pin(session, {"url": url, "title": "Godot", "state": "found"})
    assert notebook.pin(session, {"url": url, "title": "Godot", "state": "found"}) is False
    assert notebook.bookmarks(session)[0]["excerpt"] == ""
    assert notebook.pin(session, {
        "url": url, "title": "Godot",
        "state": "read", "excerpt": "Official Godot Engine tutorials and examples.",
    })
    bookmarks = notebook.bookmarks(session)
    assert len(bookmarks) == 1
    assert bookmarks[0]["excerpt"] == "Official Godot Engine tutorials and examples."



@pytest.mark.asyncio
async def test_same_process_rehydrates_durable_topic_after_ephemeral_ttl(notebook):
    seen = []
    nav = WebNavigator(
        fetch_page=open_page, workspace=notebook,
        search=lambda q: seen.append(q) or [{
            "url": "https://godotengine.org/article/news",
            "title": "Godot Engine news", "snippet": "Godot Engine",
        }],
    )
    await nav.research("abre https://godotengine.org/", "owner-dm")
    old = nav.last_delivery["owner-dm"]
    nav.last_delivery["owner-dm"] = (old[0] - 1000, old[1])
    result = await nav.research("continue pesquisando", "owner-dm")
    assert result["status"] == "opened"
    assert seen == ["Godot Engine"]



@pytest.mark.asyncio
async def test_numbered_saved_links_follow_the_freshly_listed_order(notebook):
    nav = WebNavigator(fetch_page=open_page, workspace=notebook)
    notebook.pin("owner-dm", {
        "url": "https://godotengine.org/learn", "title": "Godot Learn",
        "state": "found",
    })
    notebook.pin("owner-dm", {
        "url": "https://godotengine.org/releases", "title": "Godot Releases",
        "state": "found",
    })
    displayed = await nav.research("mostra meus links salvos", "owner-dm")
    assert displayed["references"][0]["url"] == "https://godotengine.org/releases"
    assert displayed["references"][1]["url"] == "https://godotengine.org/learn"
    followed = await nav.research("abre o link 2", "owner-dm")
    assert followed["status"] == "opened"
    assert followed["sources"][0]["url"] == "https://godotengine.org/learn"


@pytest.mark.asyncio
@pytest.mark.parametrize("deep", [False, True])
async def test_run03_empty_research_recovers_topic_without_inventing_sources(notebook, deep):
    nav=WebNavigator(fetch_page=open_page,search=lambda _: [],workspace=notebook)
    result=await nav.research("pesquise "+("a fundo " if deep else "")+"Godot Engine","owner-dm")
    assert result["status"]=="failed" and not result["sources"] and not result["references"]
    assert not {"topic","query","discovered_at"}.intersection(result)
    record=notebook.recent("owner-dm")[0]
    assert record["topic"]=="Godot Engine" and record["entries"]==[]
    assert record["status"]=="failed"
    queries=[]
    restarted=WebNavigator(fetch_page=open_page,workspace=notebook,search=lambda q:
        queries.append(q) or [{"url":"https://godotengine.org/releases","title":"Godot Engine","snippet":"Godot Engine"}])
    other=await restarted.research("continue pesquisando","other-dm")
    assert other["status"]=="failed" and not queries
    resumed=await restarted.research("continue pesquisando","owner-dm")
    assert resumed["status"]=="opened"
    if deep:
        assert resumed["depth"]=="deep"
        assert set(queries)=={"Godot Engine","Godot Engine documentação","Godot Engine limitações","Godot Engine comparação"}
    else:
        assert queries==["Godot Engine"]


@pytest.mark.asyncio
async def test_run03_failure_does_not_reuse_old_links(notebook):
    nav=WebNavigator(fetch_page=open_page,search=lambda _: [],workspace=notebook)
    await nav.research("abre https://godotengine.org","owner-dm")
    await nav.research("pesquise Blender","owner-dm")
    restarted=WebNavigator(fetch_page=open_page,search=lambda _: [],workspace=notebook)
    capture=await restarted.research("mim envie o print real","owner-dm")
    assert capture["status"]=="failed"
    assert not restarted.current_delivery("owner-dm")["sources"]
    assert not restarted.current_public_references("owner-dm")


@pytest.mark.asyncio
async def test_run03_refinement_uses_previous_subject_and_fresh_discovery(notebook):
    calls=[]
    nav=WebNavigator(fetch_page=open_page, search=lambda q: calls.append(q) or [
        {"url":"https://godotengine.org/releases","title":"Godot Engine Android","snippet":"Godot Engine Android"}
    ], workspace=notebook)
    await nav.research("pesquise Godot Engine","owner-dm")
    result=await nav.research("continue pesquisando com foco em Android","owner-dm")
    assert result["status"]=="opened"
    assert calls==["Godot Engine","Godot Engine Android"]
    assert notebook.recent("owner-dm")[0]["topic"]=="Godot Engine Android"
    assert (await nav.research("continue pesquisando com foco em Android","other-dm"))["status"]=="failed"
    assert len(calls)==2


@pytest.mark.asyncio
async def test_run03_expired_failed_search_does_not_restore_or_reuse_prior_topic(notebook, monkeypatch):
    nav=WebNavigator(fetch_page=open_page,search=lambda _: [],workspace=notebook)
    await nav.research("pesquise Godot Engine","owner-dm")
    recent=notebook.recent
    monkeypatch.setattr(notebook,"recent",lambda *a,**kw:[
        {**r,"recorded_at":"2000-01-01T00:00:00Z"} for r in recent(*a,**kw)
    ])
    restarted=WebNavigator(fetch_page=open_page,search=lambda _: pytest.fail("expired search must not execute"),workspace=notebook)
    assert (await restarted.research("continue pesquisando","owner-dm"))["reason"]=="WEB_SEARCH_CONTEXT_REQUIRED"


@pytest.mark.asyncio
async def test_explicit_url_uses_later_relevant_passage_and_recalls_after_restart(notebook, monkeypatch):
    from amora.web_tools import navigator

    calls = []
    final = "https://catalogo.example.org/item"
    header = "<p>Documentação pública para instalação de controle e painel.</p>" * 65
    content = ("<title>Catálogo</title><main>" + header
               + "<p>A garantia estendida é de 24 meses. O preço final é R$ 149,90.</p></main>")

    def http_get(url):
        calls.append(url)
        return final, 200, {"content-type": "text/html; charset=utf-8"}, content.encode()

    monkeypatch.setattr(navigator, "_http_get", http_get)
    nav = WebNavigator(workspace=notebook)
    turn = await nav.research(f"qual a garantia e o preço em {final}?", "owner-dm")
    assert len(turn["sources"][0]["text"]) <= navigator.MAX_SOURCE_TEXT
    assert "24 meses" in turn["sources"][0]["text"] and "149,90" in turn["sources"][0]["text"]
    assert "_evidence_text" not in turn["sources"][0]
    assert calls == [final]
    # A generic open may only surface the introduction, but a follow-up
    # can retrieve a later passage from the private bounded notebook.
    generic = await nav.research(f"abre {final}", "owner-dm")
    assert "149,90" not in generic["sources"][0]["text"]
    restarted = WebNavigator(workspace=notebook)
    note = await restarted.research("Qual o preço na página anterior?", "owner-dm")
    assert note["stored_evidence"]["url"] == final
    assert note["stored_evidence"]["state"] == "read"
    assert "149,90" in note["stored_evidence"]["excerpt"]
    assert not note["sources"] and calls == [final, final]
    assert "evidence_corpus" not in str(note)
    saved = await restarted.research("Guarda o preço dessa página.", "owner-dm")
    assert saved["status"] == "saved"
    assert "149,90" in notebook.bookmarks("owner-dm")[0]["excerpt"]
    assert notebook.bookmarks("owner-dm")[0]["reason"] == "o preço"
    missing = await restarted.research("Guarda o distribuidor dessa página.", "owner-dm")
    assert missing["reason"] == "WEB_WORKSPACE_NO_READ_EVIDENCE"
    assert calls == [final, final]
    denied = await restarted.research("Qual o preço na página anterior?", "other-dm")
    assert denied["reason"] == "WEB_REFERENCE_NOT_FOUND"


@pytest.mark.asyncio
async def test_follow_without_links_preserves_numbered_results_after_restart(notebook):
    urls = ["https://godotengine.org/first", "https://godotengine.org/second"]
    fetch = lambda _: [{"url": url, "title": "Godot Engine examples", "snippet": "Godot"}
                       for url in urls]
    nav = WebNavigator(fetch_page=open_page, search=fetch, workspace=notebook)
    await nav.research("pesquisa Godot Engine", "owner-dm")
    await nav.research("abre o link 1", "owner-dm")
    restarted = WebNavigator(fetch_page=open_page, workspace=notebook)
    result = await restarted.research("abre o link 2", "owner-dm")
    assert result["sources"][0]["url"] == urls[1]


def test_targeted_history_delivery_does_not_append_unrelated_links():
    from amora.messaging.web_delivery import compose_web_delivery

    unrelated = [{"url": "https://example.org/no"}]
    text, _ = compose_web_delivery(
        "Não achei esse detalhe.", intent=WebIntent("describe_link", "current"),
        owner_verified=True, sources=unrelated, session_references=unrelated)
    assert "https://" not in text
    actual = [{"url": "https://example.org/yes"}]
    delivered, _ = compose_web_delivery(
        "Preço conforme o histórico.", intent=WebIntent("describe_link", "current"),
        owner_verified=True, references=actual, sources=unrelated, session_references=unrelated)
    assert "não relida agora" in delivered and "https://example.org/yes" in delivered
    assert "https://example.org/no" not in delivered


def test_private_corpus_redacts_credential_urls_and_registered_literals(notebook, monkeypatch):
    page = open_page("https://example.org/")
    page["text"] += " https://example.org/login?access_token=not-logged"
    notebook.record_visit("owner-dm", {"action": "open", "status": "opened",
                          "sources": [page]},
                         private_evidence={page["url"]: page["text"]})
    entry = notebook.recent("owner-dm")[0]["entries"][0]
    assert "[link omitido]" in entry["evidence_corpus"]
    assert "not-logged" not in str(entry)
    monkeypatch.setenv("AMORA_CONFIDENTIAL_LITERALS_JSON", '["fictitious confidential marker"]')
    page["text"] += " fictitious confidential marker"
    notebook.record_visit("owner-dm", {"action": "open", "status": "opened",
                          "sources": [page]},
                         private_evidence={page["url"]: page["text"]})
    assert "fictitious confidential marker" not in str(notebook.recent("owner-dm"))
