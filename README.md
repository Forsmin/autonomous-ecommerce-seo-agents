# Autonomous Multi-Agent E-Commerce SEO System

## 🎥 Architecture Walkthrough & Design Decisions (Demo Video)

https://github.com/user-attachments/assets/0bee843b-0fc8-404c-a333-dcd94faeaa4a

## 📸 Live CLI, Audit & Production Preview

### 1. Autonomous Pipeline Configuration & Execution
![CLI Configuration & Execution](docs/cli-autopilot.png)

### 2. QA Critic Rubric Scorecard (Self-Correction Loop)
![QA Critic Rubric](docs/critic-rubric.png)

### 3. Live WooCommerce Deployment (Generated Copy, Internal Links & FAQ)
![Live WooCommerce Output](docs/woocommerce-live.png)

An end-to-end, self-correcting multi-agent SEO and marketplace growth pipeline built with **Python**, **LangGraph**, **LLMs (Gemini / OpenAI)**, and **WooCommerce API**.

Designed to automate technical SEO, content generation, internal linking, Google Search Console (GSC) opportunity discovery, and price-comparison marketplace feeds (Torob & Emalls). *(Currently deployed on a high-volume Persian fashion store, easily adaptable to any language via prompt configuration).* 

---

## System Architecture

The pipeline operates as a stateful directed graph with an automated quality-assurance feedback loop:

```mermaid
flowchart LR
    A[Keyword Strategist] --> B[Trend Watcher]
    B --> C[SERP Researcher]
    C --> D[SEO Copywriter]
    D --> E[Internal Linker]
    E --> F[Tech SEO & Schema]
    F --> G{QA Critic >= 88}
    G -- Pass --> H[CMS Deployer]
    G -- Revise --> D
```

### Core Autonomous Agents
* **Keyword & Multi-Channel Title Strategist:** Derives high-intent keywords from product attributes, SERP suggestions, and GSC data while preventing keyword cannibalization across the site index. Generates separate titles for Google SEO (`<= 60 chars`) and marketplace crawlers (Torob & Emalls).
* **Trend & Seasonality Watcher:** Aligns content and product recommendations with seasonal demand and rising search queries.
* **SERP Researcher:** Analyzes top-ranking competitors via Tavily/SERP APIs to identify content gaps and structural benchmarks.
* **SEO Copywriter (`Writer`):** Produces structured, natural e-commerce copy, sizing/fabric guides, and FAQs strictly grounded in real product catalog data (zero hallucination guardrails).
* **Context-Aware Internal Linker:** Maintains a local site knowledge graph (`site_knowledge_graph.json`) to eliminate orphan pages and inject gender/category-matched internal links.
* **Technical SEO & Schema Generator:** Builds and validates JSON-LD structured data (`Product`, `CollectionPage`, `FAQPage`, `BreadcrumbList`).
* **QA Critic (`Self-Correction Loop`):** Runs deterministic hard checks (keyword density, meta limits, schema validity, catalog grounding) alongside an LLM rubric audit. Automatically triggers revisions until the score passes the threshold (`88/100`).
* **24/7 Scheduler & Off-Page PR:** Automates daily feed updates, periodic GSC-driven optimizations, and weekly backlink prospecting with executive reports.

---

## Quick Start

### 1. Installation
```bash
pip install -r requirements.txt
```

### 2. Configuration
Create a `.env` file in the root directory and configure your credentials:
```env
LLM_API_KEY=your_api_key
LLM_BASE_URL=https://avalai.ir```

### 3. Usage
* **Run in Auto-Pilot (Dry Run):**
  ```bash
  python main.py --auto-pilot --dry-run
  ```
* **Optimize a Specific URL (Live):**
  ```bash
  python main.py --url "https://yourstore.com" --live
  ```
* **Start 24/7 Autonomous Scheduler:**
  ```bash
  python scheduler.py --loop
  ```
