import json
import logging

from bot.schedule import next_week_range

logger = logging.getLogger(__name__)


def _build_category_text(categories: list) -> str:
    lines = []
    for cat in categories:
        if isinstance(cat, dict):
            lines.append(f"- {cat['name']}: {cat.get('description') or ''}")
        else:
            lines.append(f"- {cat}")
    return "\n".join(lines)


def build_prompt(source_name: str, text: str, categories: list,
                 start: str, end: str, extract_urls: bool = False,
                 source_urls: list[str] | None = None,
                 rules: list | None = None) -> str:
    cat_text = _build_category_text(categories)

    fields = [
        '- "title": short event title',
        '- "date": date string (ISO format if possible, or as listed)',
        '- "category": which category it matches',
        '- "venue": venue name if available',
        '- "description": one-sentence summary',
    ]
    if extract_urls:
        fields.append('- "url": direct link to the individual event detail page (a unique URL for this specific event). Do NOT use the listing/overview page URL. If no event-specific link exists, set to null')

    fields_text = "\n".join(fields)
    rules_text = "\n".join(f"- {r}" for r in (rules or []))

    url_warning = ""
    if extract_urls and source_urls:
        examples = ", ".join(source_urls[:3])
        url_warning = f"""
URL RULES:
- The "url" field must link to the INDIVIDUAL event page, not the listing page you are reading.
- These are the listing page URLs (do NOT use them as event URLs): {examples}
- Look for links in the content that point to individual event detail pages.
- If you cannot find a specific event URL that is different from the listing page, set "url" to null.
"""

    return f"""You are analyzing content from "{source_name}" to find events or items happening between {start} and {end}.

Categories of interest:
{cat_text}

Extract any events, screenings, meetups, concerts, or other items that:
1. Fall within the date range {start} to {end}
2. Match at least one of the categories above based on their description

STRICT RULES:
{rules_text}
{url_warning}
Return a JSON array of objects with these fields:
{fields_text}

If nothing matches, return an empty array: []
Return ONLY valid JSON, no markdown fences or other text.

Content:
{text}"""


async def _call_gemini(prompt: str, config: dict) -> str | None:
    from google import genai
    from google.genai import types

    llm = config["llm"]
    client = genai.Client(api_key=llm["gemini_api_key"])
    response = await client.aio.models.generate_content(
        model=llm["model"], contents=prompt,
        config=types.GenerateContentConfig(temperature=0),
    )

    usage = response.usage_metadata
    if usage:
        logger.info("Gemini usage: %d input, %d output tokens",
                     usage.prompt_token_count, usage.candidates_token_count)

    return response.text


async def _call_anthropic(prompt: str, config: dict) -> str | None:
    import anthropic

    llm = config["llm"]
    api_key = llm["anthropic_api_key"]
    base_url = llm.get("anthropic_base_url")

    kwargs = {"api_key": api_key}
    if base_url:
        kwargs["base_url"] = base_url
    client = anthropic.AsyncAnthropic(**kwargs)
    response = await client.messages.create(
        model=llm["model"],
        max_tokens=llm["max_tokens"],
        messages=[{"role": "user", "content": prompt}],
    )

    logger.info("Anthropic usage: %d input, %d output tokens",
                 response.usage.input_tokens, response.usage.output_tokens)

    return response.content[0].text if response.content else None


PROVIDERS = {
    "gemini": _call_gemini,
    "anthropic": _call_anthropic,
}


def _normalize_url(url: str) -> str:
    url = url.rstrip("/")
    for prefix in ("https://www.", "http://www.", "https://", "http://"):
        if url.startswith(prefix):
            return url[len(prefix):]
    return url


def _strip_listing_urls(items: list[dict], source_urls: list[str]) -> None:
    blocked = {_normalize_url(u) for u in source_urls}
    for item in items:
        url = item.get("url")
        if url and _normalize_url(url) in blocked:
            item["url"] = None


async def analyze_source(source_name: str, text: str, categories: list,
                         config: dict, extract_urls: bool = False,
                         source_urls: list[str] | None = None) -> list[dict]:
    schedule = config["schedule"]
    range_start, range_end = next_week_range(schedule["timezone"], schedule["lookahead_days"])
    rules = config.get("prompt_rules", [])
    prompt = build_prompt(source_name, text, categories,
                          range_start.isoformat(), range_end.isoformat(),
                          extract_urls=extract_urls, source_urls=source_urls,
                          rules=rules)

    provider = config["llm"]["provider"]
    call_fn = PROVIDERS.get(provider)
    if not call_fn:
        logger.error("Unknown LLM provider: %s", provider)
        return []

    raw_text = await call_fn(prompt, config)

    if not raw_text:
        logger.warning("Empty LLM response for %s", source_name)
        return []

    try:
        raw = raw_text.strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1]
            raw = raw.rsplit("```", 1)[0]
            raw = raw.strip()
        # Try to find JSON array in the response
        if not raw.startswith("["):
            arr_start = raw.find("[")
            arr_end = raw.rfind("]")
            if arr_start != -1 and arr_end != -1:
                raw = raw[arr_start:arr_end + 1]
        items = json.loads(raw)
        if not isinstance(items, list):
            return []
        if extract_urls and source_urls:
            _strip_listing_urls(items, source_urls)
        return items
    except (json.JSONDecodeError, IndexError):
        logger.warning("Failed to parse LLM response for %s: %.200s", source_name, raw_text)
        return []
