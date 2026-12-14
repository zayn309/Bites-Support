import logging
import re
from typing import Literal

from langchain_core.messages import AIMessage, SystemMessage

from dotenv import load_dotenv
from langgraph.graph import StateGraph, END, MessagesState
from langchain.agents import create_agent
from app.helper import clean_history, language_instruction
from app.llm import get_llm
from app.tools import ORDER_TOOLS, BILLING_TOOLS, FAQ_TOOLS, repo
from app.approvals import find_open_approval
from app.prompts import SUPERVISOR, ORDER_AGENT, BILLING_AGENT, FAQ_AGENT
from app.logging_config import setup_logging

import sqlite3
from pathlib import Path
from langgraph.checkpoint.sqlite import SqliteSaver


load_dotenv(Path(__file__).resolve().parent.parent / ".env")
setup_logging()
logger = logging.getLogger(__name__)

llm = get_llm()

order_agent = create_agent(llm, ORDER_TOOLS, system_prompt=ORDER_AGENT)
billing_agent = create_agent(llm, BILLING_TOOLS, system_prompt=BILLING_AGENT)
faq_agent = create_agent(llm, FAQ_TOOLS, system_prompt=FAQ_AGENT)

DB_PATH = Path(__file__).parent.parent / "checkpoints.sqlite"
conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
checkpointer = SqliteSaver(conn)

def supervisor_node(state: MessagesState) -> dict:
    recent = state["messages"][-4:]  
    decision = llm.invoke([("system", SUPERVISOR)] + recent)
    route = decision.content.strip().lower()
    logger.info("Supervisor routed to: %s", route)
    if route not in ("order", "billing", "faq"):
        logger.warning("Unrecognized route '%s', defaulting to faq", route)
        route = "faq"
    return {"route": route}

class RoutedState(MessagesState):
    route: str

def order_node(state: RoutedState) -> dict:
    clean = clean_history(state["messages"])
    clean.append(language_instruction(clean))
    result = order_agent.invoke({"messages": clean})
    reply = result["messages"][-1]
    return {"messages": [reply]}


# A reply that says a refund was done, or is about to be done ("I've processed", "has been submitted",
# "I'll go ahead", "one moment"). Used with the database to catch the model claiming a refund it never issued.
REFUND_CLAIM = re.compile(
    r"\b(i've|i have|we've|we have|has been|have been|is being)\s+(fully\s+)?(processed|issued|submitted|initiated|refunded)"
    r"|\b(i'll|i will|let me|i'm going to)\s+(now\s+)?(go ahead|process|submit|issue)"
    r"|one moment"
    r"|تم (استرداد|إرجاع|ترجيع|رد|تقديم)|سيتم|هيتم",
    re.IGNORECASE,
)


def _claims_unbacked_refund(reply: str, clean) -> bool:
    """True if the reply claims a refund, but the database has no pending/approved refund to back it."""
    text = reply.replace("\u2019", "'")
    if not REFUND_CLAIM.search(text):
        return False
    order_ids = set(re.findall(r"\b\d{4}\b", text + " " + str(clean[-2].content if len(clean) > 1 else "")))
    if not order_ids:
        return True
    return any(find_open_approval(oid) is None for oid in order_ids if repo.get(oid))


RETRY_NUDGE = ("Your reply said a refund was or will be processed, but you never called issue_refund. "
               "If the refund is justified under policy, call issue_refund now and report its exact result. "
               "If it is not justified, reply again without claiming a refund. "
               "Write your reply to the customer as a fresh answer: do not mention this correction, "
               "and do not describe a request you just created as 'already' existing.")


def _called(messages, tool_name: str) -> bool:
    return any(tc["name"] == tool_name for m in messages for tc in (getattr(m, "tool_calls", None) or []))


def billing_node(state: RoutedState) -> dict:
    clean = clean_history(state["messages"])
    clean.append(language_instruction(clean))
    result = billing_agent.invoke({"messages": clean})
    reply = result["messages"][-1]

    # Guard: never let the bot claim a refund that issue_refund didn't actually perform.
    if not _called(result["messages"], "issue_refund") and _claims_unbacked_refund(str(reply.content), clean):
        logger.warning("Billing agent claimed a refund without calling issue_refund; retrying once")
        result = billing_agent.invoke({"messages": result["messages"] + [SystemMessage(RETRY_NUDGE)]})
        reply = result["messages"][-1]
        if not _called(result["messages"], "issue_refund") and _claims_unbacked_refund(str(reply.content), clean):
            logger.error("Billing agent still claimed a refund without issuing it; returning a safe reply")
            arabic = "Arabic" in str(clean[-1].content)
            reply = AIMessage(
                "معلش، مقدرتش أكمّل طلب الاسترداد دلوقتي. ممكن تبعت طلبك تاني؟" if arabic else
                "Sorry, I couldn't complete the refund request just now. Could you send your request again?"
            )
    return {"messages": [reply]}


def faq_node(state: RoutedState) -> dict:
    clean = clean_history(state["messages"])
    clean.append(language_instruction(clean))
    result = faq_agent.invoke({"messages": clean})
    reply = result["messages"][-1]
    return {"messages": [reply]}


def route_selector(state: RoutedState) -> Literal["order", "billing", "faq"]:
    return state["route"]


builder = StateGraph(RoutedState)
builder.add_node("supervisor", supervisor_node)
builder.add_node("order", order_node)
builder.add_node("billing", billing_node)
builder.add_node("faq", faq_node)

builder.set_entry_point("supervisor")
builder.add_conditional_edges("supervisor", route_selector, {
    "order": "order",
    "billing": "billing",
    "faq": "faq",
})
builder.add_edge("order", END)
builder.add_edge("billing", END)
builder.add_edge("faq", END)

graph = builder.compile(checkpointer=checkpointer)


if __name__ == "__main__":
    import uuid
    thread_id = str(uuid.uuid4())  # one conversation per CLI run
    config = {"configurable": {"thread_id": thread_id}}

    while True:
        q = input("You: ")
        logger.info("User message: %s", q)
        try:
            result = graph.invoke({"messages": [("user", q)]}, config=config)
            reply = result["messages"][-1].content
        except Exception:
            logger.exception("Graph invocation failed")
            reply = "Sorry, something went wrong. Please try again."
        print("Bot:", reply)