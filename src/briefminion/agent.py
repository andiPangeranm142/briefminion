"""BriefMinion workflow orchestration on top of the OpenMinion Python SDK.

One brief run has four phases, each a separate Agent sharing one session:

1. Research, the agent drives ``search_news`` + ``fetch_article`` itself.
2. Digest, a bounded subagent fetches the sources itself with
   ``fetch_article`` and distils them into facts.
3. Compose, the agent verifies the sources with ``fetch_article``,
   then returns the brief as validated structured output.
4. Save, the agent calls the approval-gated ``save_brief`` tool.

Phases 1-4 have deterministic fallbacks (logged in the run record) so a
flaky free-tier model degrades the run instead of killing it: a failed
research turn continues with whatever the tools already fetched, a
failed digest or compose is rebuilt deterministically, and a failed
agent-driven save falls back to a direct (still approval-gated) save.

Why the digest subagent and the composer fetch articles themselves
instead of working from pasted text: the SDK's freshness verifier only
accepts tool-output evidence produced in the agent's own turn, text
pasted into the prompt does not count, and a turn classified as
time-sensitive with no tool evidence is replaced by a refusal (see
docs/BUILDING_BLOCKS.md finding 17). Giving each phase its own
``fetch_article`` call satisfies the guard honestly: each phase reads
the sources it cites.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import date
from typing import Any, Callable

from openminion import (
    Agent,
    AgentOutputValidationError,
    ProviderError,
    TurnTimeoutError,
    subagent,
)

from .models import Brief, SourceItem, render_markdown, slugify
from .rss import fetch_url_text, search_news_items
from .tools import FetchedArticle, RunStore, create_tools

RESEARCH_INSTRUCTIONS = (
    "You are BriefMinion, a research assistant. Call search_news EXACTLY "
    "ONCE for the user's topic (it returns a JSON object with a 'results' "
    "list of title, url, published and source), then call fetch_article "
    "for at most {max_sources} URLs from those results (it returns a JSON "
    "object with title, url, published_at and text). If a fetch fails, "
    "try the next URL from the SAME search results; NEVER search again. "
    "As soon as you have fetched {max_sources} articles, or a tool says "
    "the budget is used, STOP calling tools and reply with one line per "
    "article you fetched: title and URL."
)

DIGEST_INSTRUCTIONS = (
    "You distil news articles into facts. Call fetch_article ONCE for "
    "each source URL given by the user (do not fetch any URL twice), "
    "then distil what you fetched. Return at most 1200 characters: one "
    "short paragraph of key facts with dates, then one line per source "
    "in the form 'TITLE | DATE | one-fact summary'. Use only the "
    "articles you fetched; do not invent facts."
)

COMPOSE_INSTRUCTIONS = (
    "You write research briefs. Call fetch_article for exactly ONE "
    "source URL given by the user to verify it, then return JSON only "
    "with fields: title, summary (2-3 sentences), key_points (up to 6 "
    "short bullets), timeline (up to 6 dated events with date and "
    "event), sources (title, url, published). Base every claim on the "
    "digest and sources given; never invent facts or URLs."
)

SAVE_INSTRUCTIONS = (
    "You save finished briefs. Call save_brief exactly once with the "
    "filename and markdown content given by the user."
)

ASK_INSTRUCTIONS = (
    "Answer questions about the research brief in this session. If the "
    "answer is not in the brief, say so plainly instead of guessing."
)

RATE_LIMIT_BACKOFF_SECONDS = (20, 45, 75)


def _is_rate_limit(error: ProviderError) -> bool:
    text = f"{error.code} {error.message}".lower()
    return "429" in text or "rate" in text or "quota" in text


def run_with_retry(
    agent: Agent, message: str, log: Callable[[str], None], **kwargs: Any
):
    """Run one agent turn, retrying rate limits with backoff."""
    attempts = list(RATE_LIMIT_BACKOFF_SECONDS) + [None]
    last_error: Exception | None = None
    for wait in attempts:
        try:
            return agent.run(message, **kwargs)
        except ProviderError as exc:
            last_error = exc
            if _is_rate_limit(exc) and wait is not None:
                log(f"rate limited ({exc.code}); waiting {wait}s before retry")
                time.sleep(wait)
                continue
            raise
        except TurnTimeoutError as exc:
            last_error = exc
            if wait is not None:
                log(f"turn timed out; retrying once after {wait}s")
                time.sleep(wait)
                continue
            raise
    assert last_error is not None  # for type checkers; loop always returns/raises
    raise last_error


def make_approval_callback(auto_approve: bool) -> Callable[[str, dict, str], bool]:
    """Build an approval callback: auto-approve with --yes, else ask on stdin."""

    def decide(tool_name: str, args: dict[str, Any], approval_id: str) -> bool:
        if auto_approve:
            print(f"approval: auto-approved {tool_name} ({approval_id})", file=sys.stderr)
            return True
        filename = args.get("filename", "?")
        try:
            answer = input(
                f"Approve {tool_name} writing '{filename}'? [y/N] "
            ).strip().lower()
        except EOFError:
            return False  # no terminal to ask on: deny, never crash
        return answer in {"y", "yes"}

    return decide


def _fallback_fetch(store: RunStore, max_sources: int, log: Callable[[str], None]) -> None:
    """Deterministic fallback: fetch the top search results directly."""
    log("agent fetched 0 articles; falling back to direct fetch of top results")
    for item in store.search_results[:max_sources]:
        try:
            text = fetch_url_text(item.link, max_chars=2000)
        except Exception as exc:  # noqa: BLE001 - one bad URL must not kill the run
            log(f"fallback fetch failed for {item.link}: {exc}")
            continue
        if text:
            store.articles.append(
                FetchedArticle(
                    url=item.link,
                    title=item.title,
                    text=text,
                    published=item.published,
                )
            )


def _digest_fallback(articles: list[FetchedArticle]) -> str:
    """Deterministic fallback digest: truncated article texts, joined."""
    parts = [f"{a.title}\n{a.text[:600]}" for a in articles]
    return "\n\n".join(parts)[:4000]


def _compose_fallback(
    topic: str, digest: str, articles: list[FetchedArticle]
) -> Brief:
    """Deterministic fallback brief: digest sentences + source list.

    Used when the composer cannot return valid structured output after
    retries. Every field comes from fetched material; nothing is invented.
    """
    sentences = [s.strip() for s in digest.replace("\n", " ").split(". ") if s.strip()]
    summary = ". ".join(sentences[:2]).strip()
    if summary and not summary.endswith("."):
        summary += "."
    key_points = [
        (s[:140] + ("..." if len(s) > 140 else "")).strip()
        for s in sentences[:6]
    ]
    return Brief(
        title=f"Research brief: {topic}",
        summary=summary or f"Recent coverage of {topic} (see sources).",
        key_points=key_points or [f"See the sources on {topic}."],
        timeline=[],
        sources=[
            {
                "title": a.title,
                "url": a.url,
                "published": a.published,
            }
            for a in articles
        ],
    )


def ground_sources(brief: Brief, articles: list[FetchedArticle]) -> Brief:
    """Keep only sources the run actually fetched.

    The composer can invent a source; the brief must not cite anything the
    tools did not retrieve. Matching sources keep the fetched title and
    date; if none match, the fetched list itself becomes the source list.
    """
    fetched = {article.url: article for article in articles}
    kept = [
        SourceItem(
            title=fetched[source.url].title,
            url=source.url,
            published=fetched[source.url].published,
        )
        for source in brief.sources
        if source.url in fetched
    ]
    if not kept:
        kept = [
            SourceItem(title=a.title, url=a.url, published=a.published)
            for a in articles
        ]
    return brief.model_copy(update={"sources": kept})


def run_brief(
    topic: str,
    agent_id: str | None = None,
    model: str | None = None,
    out_dir: str = "briefs",
    max_sources: int = 4,
    auto_approve: bool = False,
    config_path: str | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the full brief workflow. Returns the run record."""
    log = log or (lambda message: print(message, file=sys.stderr))
    started = time.monotonic()
    slug = slugify(topic)
    session_id = f"briefminion-{slug}"
    day = date.today().isoformat()
    filename = f"{slug}-{day}.md"
    record: dict[str, Any] = {
        "topic": topic,
        "session_id": session_id,
        "agent_id": agent_id,
        "model": model,
        "fallbacks": [],
        "phases": {},
    }

    store = RunStore()
    search_news, fetch_article, save_brief = create_tools(
        store, out_dir, max_sources=max_sources
    )
    approval = make_approval_callback(auto_approve)

    # Phase 1, research: the agent drives search + fetch.
    phase_started = time.monotonic()
    with Agent(
        agent_id=agent_id,
        model=model,
        config_path=config_path,
        instructions=RESEARCH_INSTRUCTIONS.format(max_sources=max_sources),
        tools=[search_news, fetch_article],
        forced_tools=["search_news"],
        session_id=session_id,
    ) as agent:
        try:
            research = run_with_retry(
                agent,
                f"Research this topic: {topic}",
                log,
                timeout_seconds=300,
            )
            log(f"research: {research.text.strip()[:300]}")
        except (ProviderError, TurnTimeoutError) as exc:
            # The turn failed (rate limit, timeout, or a tripped budget)
            # but the tools may already have fetched articles: continue
            # with what the store holds instead of losing the run.
            if store.articles:
                record["fallbacks"].append("research-turn")
                log(
                    f"research turn failed ({exc}) but {len(store.articles)} "
                    "article(s) were fetched; continuing with them"
                )
            else:
                raise

        if not store.articles and store.search_results:
            record["fallbacks"].append("fetch")
            _fallback_fetch(store, max_sources, log)
        if not store.articles and not store.search_results:
            # The agent's search came back empty (or never ran): one
            # deterministic direct search + fetch before giving up.
            record["fallbacks"].append("research")
            log("agent search returned nothing; trying a direct search")
            try:
                store.search_results = search_news_items(topic, max_results=8)
            except Exception as exc:  # noqa: BLE001 - logged, then give up cleanly
                log(f"direct search failed: {exc}")
            if store.search_results:
                _fallback_fetch(store, max_sources, log)
        if not store.articles:
            raise RuntimeError(
                "No articles could be fetched for this topic; "
                "search returned nothing usable."
            )

        # Phase 2, digest: a bounded subagent fetches the sources itself
        # (so the SDK's freshness verifier sees tool evidence in the
        # subagent's own turn) and distils them into facts.
        digest_started = time.monotonic()
        digest = ""
        try:
            summarizer = subagent(
                agent,
                name="summarizer",
                instructions=DIGEST_INSTRUCTIONS,
                tools=[fetch_article],
                timeout_seconds=180,
            )
            source_list = "\n\n".join(
                f"SOURCE: {a.title}\nURL: {a.url}\nPublished: {a.published or 'unknown'}"
                for a in store.articles
            )
            digest = run_with_retry(
                summarizer,
                "Distil these articles (fetch each URL with fetch_article "
                f"first, then distil what you fetched):\n\n{source_list}",
                log,
            ).text
        except (ProviderError, TurnTimeoutError) as exc:
            record["fallbacks"].append("digest")
            log(f"subagent digest failed ({exc}); using fallback digest")
            digest = _digest_fallback(store.articles)
        record["phases"]["digest_seconds"] = round(time.monotonic() - digest_started, 1)
    record["phases"]["research_seconds"] = round(time.monotonic() - phase_started, 1)
    record["articles_fetched"] = len(store.articles)

    # Phase 3, compose: verified sources, then validated structured output.
    compose_started = time.monotonic()
    source_lines = "\n".join(
        f"- {a.title} | {a.url}" for a in store.articles
    )
    brief: Brief | None = None
    with Agent(
        agent_id=agent_id,
        model=model,
        config_path=config_path,
        instructions=COMPOSE_INSTRUCTIONS,
        output_type=Brief,
        tools=[fetch_article],
        forced_tools=["fetch_article"],
        session_id=session_id,
    ) as composer:
        try:
            composed = run_with_retry(
                composer,
                f"Write the research brief for: {topic}\n\n"
                f"Digest:\n{digest}\n\nSources:\n{source_lines}",
                log,
                timeout_seconds=300,
            )
            brief = composed.output
        except (AgentOutputValidationError, ProviderError, TurnTimeoutError) as exc:
            record["fallbacks"].append("compose")
            log(f"composer failed ({exc}); using deterministic compose fallback")
            brief = _compose_fallback(topic, digest, store.articles)
    record["phases"]["compose_seconds"] = round(time.monotonic() - compose_started, 1)
    brief = ground_sources(brief, store.articles)

    markdown = render_markdown(brief, topic, generated_on=day)

    # Phase 4, save: agent-driven, approval-gated.
    save_started = time.monotonic()
    saved = False
    with Agent(
        agent_id=agent_id,
        model=model,
        config_path=config_path,
        instructions=SAVE_INSTRUCTIONS,
        tools=[save_brief],
        forced_tools=["save_brief"],
        session_id=session_id,
    ) as saver:
        try:
            run_with_retry(
                saver,
                f"Save the brief with filename {filename} and this exact "
                f"markdown content:\n\n{markdown}",
                log,
                timeout_seconds=180,
                approval_callback=approval,
            )
            saved = store.saved_path is not None
        except (ProviderError, TurnTimeoutError) as exc:
            log(f"agent-driven save failed ({exc}); using direct save")
    if not saved:
        record["fallbacks"].append("save")
        if approval("save_brief", {"filename": filename}, "direct-save"):
            result = save_brief(filename, markdown)
            log(result)
            saved = store.saved_path is not None
    if not saved:
        raise RuntimeError("Brief was composed but not saved (approval denied).")
    record["phases"]["save_seconds"] = round(time.monotonic() - save_started, 1)

    record["saved_path"] = store.saved_path
    record["brief_title"] = brief.title
    record["total_seconds"] = round(time.monotonic() - started, 1)

    run_log_path = f"{out_dir}/{slug}-{day}.run.json"
    record["run_log_path"] = run_log_path
    with open(run_log_path, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=2, ensure_ascii=False)
    return record


def run_ask(
    question: str,
    topic: str,
    agent_id: str | None = None,
    model: str | None = None,
    config_path: str | None = None,
    log: Callable[[str], None] | None = None,
) -> str:
    """Ask a follow-up question in the brief's session."""
    log = log or (lambda message: print(message, file=sys.stderr))
    session_id = f"briefminion-{slugify(topic)}"
    with Agent(
        agent_id=agent_id,
        model=model,
        config_path=config_path,
        instructions=ASK_INSTRUCTIONS,
        session_id=session_id,
    ) as agent:
        result = run_with_retry(agent, question, log, timeout_seconds=180)
    return result.text
