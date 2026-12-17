from datetime import datetime

from langchain_core.messages import HumanMessage

from parking_bot.loadtest.stubs import CannedChatModel, KeywordAssistant
from parking_bot.rag import RetrievedChunk
from parking_bot.reservation import ReservationDraft

NOW = datetime(2030, 5, 1, 12, 0)


def test_keyword_assistant_routes_by_keywords():
    assistant = KeywordAssistant()

    def intent(text, active=False):
        return assistant.classify(text, [], reservation_active=active)

    assert intent("Hi!") == "smalltalk"
    assert intent("I'd like to book a parking space") == "reservation"
    assert intent("What is the status of my reservation?") == "status"
    assert intent("How much is one hour?") == "info"
    assert intent("yes", active=True) == "reservation"


def test_keyword_assistant_reads_the_booking_sentence():
    extraction = KeywordAssistant().extract_reservation(
        "I'd like to book a parking space for Olena Koval, car AA1001BB, "
        "on 2030-05-06 from 10:00 until 18:00",
        ReservationDraft(),
        now=NOW,
        pending=None,
    )

    assert (extraction.first_name, extraction.last_name) == ("Olena", "Koval")
    assert extraction.car_number == "AA1001BB"
    assert (extraction.start_at, extraction.end_at) == ("2030-05-06T10:00", "2030-05-06T18:00")


def test_keyword_assistant_finds_nothing_in_other_messages():
    extraction = KeywordAssistant().extract_reservation(
        "yes", ReservationDraft(), now=NOW, pending=None
    )

    assert extraction.model_dump(exclude_none=True) == {}


def test_keyword_assistant_answers_from_the_first_chunk():
    chunk = RetrievedChunk("prices#1", "prices.md", "Prices", "public", "One hour costs 40 UAH.")

    assert KeywordAssistant().answer("price?", [chunk], [], now=NOW) == "One hour costs 40 UAH."
    assert "do not have" in KeywordAssistant().answer("price?", [], [], now=NOW)


def test_canned_model_always_says_the_same_and_accepts_tools():
    model = CannedChatModel(text="Please approve.")

    assert model.invoke([HumanMessage("anything")]).content == "Please approve."
    assert model.bind_tools([dict]) is model
