"""Rich-based console output shared by the CLI and every agent node.

The console shows the live "debate": each agent prints what it is doing, the
critic prints its score and notes, and the deployer prints what it wrote.
"""

from __future__ import annotations

from typing import Optional

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

# One console for the whole process. `highlight=False` keeps Persian text clean.
console = Console(highlight=False, soft_wrap=False)

AGENT_COLORS: dict[str, str] = {
    "keyword_strategist": "bright_cyan",
    "trend_watcher": "bright_yellow",
    "internal_linker": "bright_green",
    "auto_pilot": "bright_blue",
    "marketplace": "bright_white",
    "gsc": "bright_cyan",
    "researcher": "cyan",
    "writer": "green",
    "tech_seo": "magenta",
    "critic": "yellow",
    "deployer": "blue",
    "human_review": "red",
    "offpage": "bright_magenta",
    "system": "white",
}

AGENT_LABELS: dict[str, str] = {
    "keyword_strategist": "استراتژیست کلیدواژه و عنوان",
    "trend_watcher": "رصد روند و فصل",
    "internal_linker": "لینک‌ساز داخلی",
    "auto_pilot": "خودران (Auto-Pilot)",
    "marketplace": "همگام‌سازی بازارگاه‌ها",
    "gsc": "سرچ کنسول گوگل",
    "researcher": "پژوهشگر / استراتژیست",
    "writer": "کپی‌رایتر",
    "tech_seo": "SEO فنی",
    "critic": "منتقد / بازرس",
    "deployer": "استقرار CMS",
    "human_review": "بازبینی انسانی",
    "offpage": "سئوی خارج از صفحه / دیجیتال‌پی‌آر",
    "system": "سیستم",
}


def log_agent(agent: str, message: str) -> None:
    """Print one escaped activity line attributed to an agent."""
    color = AGENT_COLORS.get(agent, "white")
    label = AGENT_LABELS.get(agent, agent)
    console.print(f"[bold {color}]\\[{label}][/bold {color}] {escape(message)}")


def log_system(message: str) -> None:
    log_agent("system", message)


def log_warning(message: str) -> None:
    console.print(f"[bold yellow]! هشدار:[/bold yellow] {escape(message)}")


def log_error(message: str) -> None:
    console.print(f"[bold red]× خطا:[/bold red] {escape(message)}")


def section(title: str, color: str = "white") -> None:
    console.rule(f"[bold {color}]{escape(title)}[/bold {color}]", style=color)


def panel(title: str, body: str, color: str = "white", subtitle: Optional[str] = None) -> None:
    console.print(
        Panel(
            escape(body),
            title=f"[bold {color}]{escape(title)}[/bold {color}]",
            subtitle=escape(subtitle) if subtitle else None,
            border_style=color,
        )
    )


def numbered_list(items: list[str]) -> None:
    """Print a numbered list with Rich markup escaped."""
    for i, item in enumerate(items, start=1):
        console.print(f"  [bold]{i}.[/bold] {escape(item)}")


def print_kv_table(title: str, rows: dict[str, str], color: str = "white") -> None:
    table = Table(title=title, show_header=False, border_style=color, title_style=f"bold {color}")
    table.add_column("key", style="bold")
    table.add_column("value")
    for key, value in rows.items():
        table.add_row(escape(str(key)), escape(str(value)))
    console.print(table)
