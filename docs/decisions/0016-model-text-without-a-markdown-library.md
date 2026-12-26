# 0016: The console renders model text without a Markdown library

Status: accepted, 2026-12-26 (M3 slice 5). Decided in the build session; say if it should change.

## Decision

Model output reaches the page through one component, `console/src/components/Markdown.tsx`. It understands an inline subset only: `code`, **bold**, and *italic* (with `*` or `_`, not inside a word). It builds React elements, so every other character, HTML included, is text. Links are not made clickable.

A lint rule (`no-restricted-syntax` in `console/eslint.config.js`) fails on `dangerouslySetInnerHTML` and on assignments to `innerHTML` or `outerHTML` anywhere in the console, so no other path to markup can appear unnoticed.

## Why

- **Nothing to sanitise.** Spec section 15 asks for "one sanitising Markdown component" and "raw HTML from the model is never inserted". A component that never produces HTML meets both by construction; a sanitiser is only as good as its allow-list and its updates.
- **Answers are short sentences.** The RAG answer is a list of sentences, each at most 600 characters, with citations per sentence (ADR 0014). Headings, tables and lists do not fit that shape: the sentence boundaries carry the citations, and block Markdown would cut across them.
- **No new dependency in the browser.** A Markdown parser and a sanitiser are two more packages in the supply chain of a page that holds access tokens.
- **No clickable model links.** An answer's link could be made up or planted in a document (indirect prompt injection). The sources are the citations, which open the stored passage.

## Costs of this choice

- Block Markdown (lists, headings, tables, code blocks) shows as plain text. If the SQL answers of M5 need tables, those come as data (`SqlResultTable`), not as Markdown.
- Nested emphasis is not supported, and an unclosed marker stays as written.

## Alternatives

- **`react-markdown`** (which skips raw HTML by default), optionally with `rehype-sanitize`. Full CommonMark for two dependencies and a sanitising configuration to keep right. Reconsider if answers ever need block Markdown.
- **`marked` or `markdown-it` with DOMPurify, inserted as HTML.** The pattern the spec rules out, and the one the lint rule now forbids.
- **Plain text only.** Safe, but bold and inline code are common in answers about procedures and identifiers.
