# Autonomous Multi-Agent E-Commerce SEO System

An end-to-end, self-correcting multi-agent SEO and marketplace growth pipeline built with **Python**, **LangGraph**, **LLMs (Gemini / OpenAI)**, and **WooCommerce API**.

## System Architecture

```text
Keyword Strategist --> Trend Watcher --> SERP Researcher --> SEO Copywriter
                                                                   |
CMS Deployer <-- QA Critic (Score >= 88) <-- Tech SEO <-- Internal Linker
```

## Core Features
* **Anti-Cannibalization Keyword Strategist:** Selects high-intent keywords based on real product attributes, SERP suggestions, and Google Search Console (GSC) data while preventing keyword overlap across pages.
* **Multi-Channel Title Engineering:** Generates SEO meta titles (`<= 60 chars`) alongside attribute-rich titles optimized for price-comparison crawlers (Torob & Emalls).
* **Zero-Hallucination Copywriter:** Produces structured e-commerce guides, sizing/fabric tips, and FAQs strictly grounded in real catalog data.
* **Context-Aware Internal Linker:** Maintains a site knowledge graph to eliminate orphan pages and inject category/gender-matched internal links.
* **Self-Correction QA Loop (`Critic`):** Enforces deterministic hard checks (keyword density, JSON-LD schema validity, catalog grounding) and triggers automatic revisions until passing (`88/100`).
* **24/7 Scheduler & Off-Page PR:** Automates daily feed updates, periodic GSC-driven optimizations, and weekly backlink prospecting reports.

## Quick Start

```bash
pip install -r requirements.txt
python main.py --auto-pilot --dry-run
```
