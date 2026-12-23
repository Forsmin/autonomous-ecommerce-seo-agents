Autonomous Multi-Agent E-Commerce SEO System

An end-to-end, self-correcting multi-agent SEO and marketplace growth pipeline built with Python, LangGraph, LLMs (Gemini / OpenAI), and WooCommerce API.
Designed to automate technical SEO, content generation, internal linking, Google Search Console (GSC) opportunity discovery, and price-comparison marketplace feeds (Torob & Emalls). (Currently deployed on a high-volume Persian fashion store, easily adaptable to any language via prompt configuration).

System Architecture

The pipeline operates as a stateful directed graph with an automated quality-assurance feedback loop:
Show Code
Download diagram SVG

Core Autonomous Agents

• Keyword & Multi-Channel Title Strategist: Derives high-intent keywords from product attributes, SERP suggestions, and GSC data while preventing keyword cannibalization across the site index. Generates separate titles for Google SEO (<= 60 chars) and marketplace crawlers (Torob & Emalls).
• Trend & Seasonality Watcher: Aligns content and product recommendations with seasonal demand and rising search queries.
• SERP Researcher: Analyzes top-ranking competitors via Tavily/SERP APIs to identify content gaps and structural benchmarks.
• SEO Copywriter (Writer): Produces structured, natural e-commerce copy, sizing/fabric guides, and FAQs strictly grounded in real product catalog data (zero hallucination guardrails).
• Context-Aware Internal Linker: Maintains a local site knowledge graph (site_knowledge_graph.json) to eliminate orphan pages and inject gender/category-matched internal links.
• Technical SEO & Schema Generator: Builds and validates JSON-LD structured data (Product, CollectionPage, FAQPage, BreadcrumbList).
• QA Critic (Self-Correction Loop): Runs deterministic hard checks (keyword density, meta limits, schema validity, catalog grounding) alongside an LLM rubric audit. Automatically triggers revisions until the score passes the threshold (88/100).
• 24/7 Scheduler & Off-Page PR: Automates daily feed updates, periodic GSC-driven optimizations, and weekly backlink prospecting with executive reports.

Quick Start


1. Installation

bash
git clone https://github.com/Forsmin/autonomous-ecommerce-seo-agents.git
cd autonomous-ecommerce-seo-agents
pip install -r requirements.txt
Use code with caution.

2. Configuration

Create a .env file in the root directory and configure your credentials:
env
LLM_API_KEY=your_api_key
LLM_BASE_URL=https://api.avalai.ir/v1
LLM_MODEL=gemini-2.5-flash
SERP_API_KEY=your_tavily_key
CMS_BACKEND=woocommerce
CMS_BASE_URL=https://yourstore.com
WC_CONSUMER_KEY=ck_xxxx
WC_CONSUMER_SECRET=cs_xxxx
DRY_RUN=true
Use code with caution.

3. Usage

• Run in Auto-Pilot (Dry Run):bash
python main.py --auto-pilot --dry-run
Use code with caution.
• Optimize a Specific URL (Live):bash
python main.py --url "https://yourstore.com/product-category/example/" --live
Use code with caution.
• Start 24/7 Autonomous Scheduler:bash
python scheduler.py --loop
Use code with caution.
