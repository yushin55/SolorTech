import json

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import support_chat


def client():
    app = FastAPI()
    app.include_router(support_chat.router)
    return TestClient(app)


def test_multiturn_chat_only_sends_file_summary(monkeypatch):
    monkeypatch.setattr(support_chat, "chat_settings", lambda: ("test-key", "test-model"))
    monkeypatch.setattr(support_chat, "has_capacity", lambda: True)

    def respond(request):
        assert request.headers["x-goog-api-key"] == "test-key"
        payload = json.loads(request.content)
        assert [t["role"] for t in payload["contents"]] == ["user", "model", "user"]
        previous = json.loads(payload["contents"][0]["parts"][0]["text"])
        assert previous["csv"] == {"headers": ["시간", "생산량", "설비"], "row_count": 1}
        return httpx.Response(200, json={"candidates": [{"finishReason": "STOP",
            "content": {"parts": [{"text": "측정시각에 시간 열을 지정하세요."}]}}]})

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    reply = client().post("/api/support/chat", json={
        "question": "측정시각은 어느 열인가요?", "screen": "validation", "history": [{
            "question": "어떻게 올리나요?", "screen": "start", "answer": "열 매핑을 확인하세요.",
            "csv": {"headers": ["시간", "생산량", "설비"], "row_count": 1, "rows": ["private-value"]},
        }],
    })
    assert reply.json() == {"source": "gemini", "answer": "측정시각에 시간 열을 지정하세요."}


def test_offline_chat_covers_files_and_current_screen(monkeypatch):
    monkeypatch.setattr(support_chat, "chat_settings", lambda: ("", ""))
    with client() as api:
        for question, snippet in [("어떤 파일이 필요한가요?", "파일 없이"),
                                  ("ZIP은 어디에 넣나요?", "solartech/"),
                                  ("이 화면은 뭔가요?", "PDF 저장")]:
            result = api.post("/api/support/chat", json={"screen": "report", "question": question}).json()
            assert result["source"] == "guide" and snippet in result["answer"]
        assert api.post("/api/support/chat", json={"screen": "report", "question": "  "}).status_code == 422
