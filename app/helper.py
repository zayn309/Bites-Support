import re
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage


def clean_history(messages):
    """Strip tool-call artifacts so handing off to a different specialist
    (with a different tool set) doesn't break the provider's validation."""
    cleaned = []
    for m in messages:
        if isinstance(m, HumanMessage):
            cleaned.append(m)
        elif isinstance(m, AIMessage) and not getattr(m, "tool_calls", None):
            cleaned.append(m)
        # ToolMessage and tool-calling AIMessage are intentionally dropped —
        # they belong to whichever specialist made that call, not the shared history.
    return cleaned


def language_instruction(messages):
    """Pin the reply language to the customer's latest message, decided in code, not by the model."""
    last = next((m for m in reversed(messages) if isinstance(m, HumanMessage)), None)
    text = str(last.content) if last else ""
    lang = "Arabic (use the same dialect as the customer)" if re.search(r"[\u0600-\u06FF]", text) else "English"
    return SystemMessage(f"Reply only in {lang}, the language of the customer's latest message. "
                         "Format: plain sentences or short '-' bullet lists, **bold** allowed; "
                         "never use markdown tables or headings (the chat window cannot display them).")
