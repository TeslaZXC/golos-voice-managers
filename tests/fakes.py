"""Имитации Gemini Live и ElevenLabs: тот же протокол, вместо голоса тон."""
import asyncio
import base64
import json

import numpy as np
import websockets

GEMINI = {"setup": None, "interrupted": 0, "phrases": [], "slow": 0, "deaf": 0, "lost": 0, "ask": None, "tools": []}
ELEVEN = []
TUNNEL = {"said": [], "balance": 500.0, "fail": 0, "pending": False}
VOICES = {"said": [], "fail": {}, "lists": 0}      # прямые сервисы голосов: что просили озвучить и какой ошибкой ответить
HEARD = {"text": "", "sent": 0, "wait": 0}      # второе распознавание: что оно ответит
YANDEX = {"text": "", "sent": [], "wait": 0, "fail": 0}      # быстрое распознавание: размеры присланных кусков, задержка и код ошибки
MIND = {"asked": [], "answers": [], "wait": 0, "fail": 0, "models": 0, "pause": 0}      # текстовая модель: что у неё спросили и что отвечать: текст или (текст, функция, параметры)
STREAM = {"text": "", "heard": [], "opened": 0, "down": False, "deaf": False, "cut": 0}      # потоковое распознавание: сколько секунд звука пришло на каждую отметку
EXTRACT = {"answer": {}, "by": {}, "fail": 0, "prompts": [], "lines": [], "proofs": []}
ANSWERS = ["Понял, пшеница. Какой объём в тоннах?", "Записал, сорок тонн. По какой цене?", "Спасибо, всё записал. До свидания!"]


def tone(ms, rate=24000, freq=440):
    t = np.arange(rate * ms // 1000) / rate
    return (np.sin(2 * np.pi * freq * t) * 8000).astype("<i2").tobytes()


SPOKEN = []      # что просили произнести дословно


async def gemini(ws):
    key = ws.request.headers.get("x-goog-api-key")
    setup = json.loads(await ws.recv())["setup"]
    model = setup["model"].split("/")[1]
    if "tools" in setup:      # запись приветствия идёт отдельным соединением
        GEMINI.update(setup=setup)
        GEMINI.setdefault("models", []).append(model)
    if model == GEMINI.get("down"):
        return await ws.close(1008, "model is not found")
    if key == "bad":
        return await ws.close(1007, "API key not valid. Please pass a valid API key.")
    if key == "far":
        return await ws.close(1007, "User location is not supported for the API use.")
    await ws.send(json.dumps({"setupComplete": {}}))
    turn = None
    n, heard, open_ = 0, 0, False

    async def out(**sc):
        await ws.send(json.dumps({"serverContent": sc}))

    async def say(text, ms=2000, last=False, heard=None, think=0):
        await asyncio.sleep(think)
        if heard:
            await asyncio.sleep(GEMINI["slow"])   # перебили за это время: фраза потеряна
            await ws.send(json.dumps({"serverContent": {"inputTranscription": {"text": heard}},
                                      "voiceActivity": {"type": "ACTIVITY_END"}}))
        words = text.split()
        for word in words[:len(words) - (GEMINI["lost"] if not heard else 0)]:
            await out(outputTranscription={"text": word + " "})
            if GEMINI.get("drawl") and "3.8" not in model:      # обычная живая модель отдаёт слова со скоростью речи
                await asyncio.sleep(GEMINI["drawl"])
        for _ in range(ms // 100):
            await out(modelTurn={"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000",
                                                          "data": base64.b64encode(tone(100)).decode()}}]})
            await asyncio.sleep(0.02)
        if last:
            await ws.send(json.dumps({"toolCall": {"functionCalls": [{"id": "1", "name": "end_call", "args": {"reason": "всё собрано"}}]}}))
        await out(generationComplete=True)
        await asyncio.sleep(ms * 0.0008)
        await out(turnComplete=True)
        if GEMINI.get("usage"):
            await ws.send(json.dumps({"usageMetadata": GEMINI["usage"]}))

    async for raw in ws:
        msg = json.loads(raw)
        data = msg.get("realtimeInput")
        if "toolResponse" in msg:
            GEMINI["tools"].append(msg["toolResponse"])
        if not data:
            continue
        if open_ and "text" in data:      # поправка к прошлой реплике
            assert data["text"].startswith("[")
            GEMINI.setdefault("notes", []).append(data["text"])
            continue
        if "text" in data and "tools" in setup:      # слова собеседника готовым текстом: новый текст перебивает прошлый ответ, как у настоящего Gemini
            GEMINI["texts"].append(data["text"])
            if turn and not turn.done():
                turn.cancel()
                GEMINI["interrupted"] += 1
                await asyncio.sleep(0.2)
                await out(interrupted=True)
                await out(turnComplete=True)
            turn = asyncio.create_task(say(ANSWERS[n % 3], last=n == 2, think=GEMINI["slow"]))
            n += 1
            continue
        if text := data.get("text"):
            SPOKEN.append(text.split("сказав: ")[1])
            turn = asyncio.create_task(say(SPOKEN[-1]))
            continue
        if "activityStart" in data:
            heard, open_ = 0, True
            if not GEMINI["deaf"]:
                await ws.send(json.dumps({"voiceActivity": {"type": "ACTIVITY_START"}}))
            if turn and not turn.done():
                turn.cancel()
                GEMINI["interrupted"] += 1
                await out(interrupted=True)
        elif "audio" in data:
            assert open_, "звук вне фразы"
            heard += len(base64.b64decode(data["audio"]["data"]))
        elif "activityEnd" in data:
            open_ = False
            GEMINI["phrases"].append(heard)
            if GEMINI["deaf"]:   # стук: настоящий Gemini на него не отвечает ничем
                GEMINI["deaf"] -= 1
                continue
            if GEMINI["ask"]:
                await ws.send(json.dumps({"toolCall": {"functionCalls": [GEMINI["ask"]]}}))
                if GEMINI.get("mute"):      # позвал функцию и молчит, пока не получит ответ
                    await ws.send(json.dumps({"serverContent": {"inputTranscription": {"text": "Реплика."}}, "voiceActivity": {"type": "ACTIVITY_END"}}))
                    continue
            turn = asyncio.create_task(say(ANSWERS[n % 3], last=n == 2, heard=f"Реплика клиента {n + 1}."))
            n += 1


async def eleven(reader, writer):
    head = (await reader.readuntil(b"\r\n\r\n")).decode()
    where = head.split(" ")[1]
    checked = where.startswith(("/v1beta/models?", "/aitunnel/balance")) or where.startswith("/yandexstt") and "content-length: 0" in head.lower()
    if checked and "SECRET" not in head:      # проверка ключа; денег за неё не берут
        plain(writer, 400 if "/v1beta" in where else 401, b'{"error":{"message":"API key not valid"}}')
    elif checked and "balance" not in where:
        plain(writer, 200 if "/v1beta" in where else 400, b"{}")
    if checked and ("SECRET" not in head or "balance" not in where):
        await writer.drain()
        return writer.close()
    if "/aitunnel/balance" in head:
        out = json.dumps({"balance": TUNNEL["balance"]}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(out) + out)
        await writer.drain()
        return writer.close()
    service = head.split(" ")[1].split("/")[1].split("?")[0]
    if service == "llm":
        return await thinker(head, reader, writer)
    if service == "yandexstt" and head.startswith("POST"):
        size = int(next(x.split(":")[1] for x in head.split("\r\n") if x.lower().startswith("content-length")))
        raw = await reader.readexactly(size)
        assert "SECRET-Y" in head and "sampleRateHertz=16000" in head and not size % 2
        YANDEX["sent"].append(round(size / 32000, 2))
        n = len(YANDEX["sent"])
        await asyncio.sleep(YANDEX["wait"](n) if callable(YANDEX["wait"]) else YANDEX["wait"])
        text = YANDEX["text"](n) if callable(YANDEX["text"]) else YANDEX["text"]
        plain(writer, YANDEX["fail"] or 200, json.dumps({"result": text}).encode())
        await writer.drain()
        return writer.close()
    if head.startswith("GET"):
        await listing(head, service, writer)
        return writer.close()
    size = int(next(x.split(":")[1] for x in head.split("\r\n") if x.lower().startswith("content-length")))
    raw = await reader.readexactly(size)
    if "/audio/transcriptions" in head:
        assert "SECRET-T" in head and b"RIFF" in raw and b'name="model"' in raw
        HEARD["sent"] += 1
        await asyncio.sleep(HEARD["wait"])
        text = HEARD["text"](HEARD["sent"]) if callable(HEARD["text"]) else HEARD["text"]
        TUNNEL["balance"] -= 0.02
        out = json.dumps({"text": text, "usage": {"cost_rub": 0.02, "balance": TUNNEL["balance"]}}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(out) + out)
        await writer.drain()
        return writer.close()
    body = json.loads(raw)
    if service in ("yandex", "fish", "cartesia", "inworld"):
        await direct(service, head, body, writer)
        await writer.drain()
        return writer.close()
    if "generateContent" in head:      # текстовая модель для разбора разговора
        if any("inlineData" in p for p in body["contents"][0]["parts"]):      # чистовая расшифровка по записи
            EXTRACT["proofs"].append(body["contents"][0]["parts"])
            plain(writer, 200, json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps({"lines": EXTRACT["lines"]})}]}}]}).encode())
            await writer.drain()
            return writer.close()
        EXTRACT["prompts"].append(body["contents"][0]["parts"][0]["text"])
        said = next((a for words, a in EXTRACT["by"].items() if words in EXTRACT["prompts"][-1]), EXTRACT["answer"])      # by — свой ответ по словам в запросе
        answer = {"candidates": [{"content": {"parts": [{"text": json.dumps(said)}]}}]}
        out = json.dumps(answer if not EXTRACT["fail"] else {"error": {}}).encode()
        code = b"503 X" if EXTRACT["fail"] else b"200 OK"
        EXTRACT["fail"] = max(0, EXTRACT["fail"] - 1)
        writer.write(b"HTTP/1.1 " + code + b"\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(out) + out)
        await writer.drain()
        return writer.close()
    if "/audio/speech" in head:
        await tunnel(head, body, writer)
        await writer.drain()
        return writer.close()
    key = next(x.split(": ")[1] for x in head.split("\r\n") if x.lower().startswith("xi-api-key"))
    ELEVEN.append({"path": head.split(" ")[1], **body})
    if key == "free":
        err = b'{"detail":{"status":"paid_plan_required"}}'
        writer.write(b"HTTP/1.1 402 X\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(err) + err)
    else:
        writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: audio/pcm\r\n\r\n")
        pcm = tone(1200, freq=880)
        for i in range(0, len(pcm), 4801):   # нечётные куски: проверяем склейку отсчётов
            writer.write(pcm[i:i + 4801])
            await writer.drain()
            await asyncio.sleep(0.01)
    await writer.drain()
    writer.close()


async def thinker(head, reader, writer):
    """Текстовая модель: список моделей и ответ потоком, по слову в сообщении."""
    assert "Api-Key SECRET-Y" in head
    if head.startswith("GET"):
        MIND["models"] += 1
        plain(writer, 200, json.dumps({"data": [{"id": f"gpt://folder/{m}/latest"} for m in ("qwen3.6-35b-a3b", "qwen4-35b-a3b")]}).encode())
        await writer.drain()
        return writer.close()
    size = int(next(x.split(":")[1] for x in head.split("\r\n") if x.lower().startswith("content-length")))
    MIND["asked"].append(json.loads(await reader.readexactly(size)))
    n = len(MIND["asked"])
    await asyncio.sleep(MIND["wait"](n) if callable(MIND["wait"]) else MIND["wait"])
    if MIND["fail"]:
        plain(writer, MIND["fail"], b'{"error":{"message":"no"}}')
        await writer.drain()
        return writer.close()
    answer = (MIND["answers"] or ANSWERS)[min(n, len(MIND["answers"] or ANSWERS)) - 1]
    text, name, args = answer if isinstance(answer, tuple) else (answer, "", {})
    writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: text/event-stream\r\n\r\n")

    async def delta(**d):
        writer.write(f"data: {json.dumps({'choices': [{'index': 0, 'delta': d}]})}\n\n".encode())
        await writer.drain()
    await delta(role="assistant", content="")
    for i, word in enumerate(text.split(" ") if text else []):
        await delta(content=(" " if i else "") + word)
        await asyncio.sleep(MIND["pause"])
    if name:      # параметры приходят кусками, как у настоящей
        raw = json.dumps(args, ensure_ascii=False)
        await delta(tool_calls=[{"index": 0, "id": f"c{n}", "type": "function", "function": {"name": name, "arguments": raw[:3]}}])
        await delta(tool_calls=[{"index": 0, "function": {"arguments": raw[3:]}}])
    writer.write(b'data: {"choices":[],"usage":{"prompt_tokens":2000,"completion_tokens":20}}\n\ndata: [DONE]\n\n')
    await writer.drain()
    writer.close()


async def flow(requests, context):
    """Потоковое распознавание Яндекса: на каждую отметку — итог, он же с обработкой, и конец фразы."""
    from app import stt_v3_pb2 as p
    assert ("authorization", "Api-Key SECRET-Y") in [tuple(x) for x in context.invocation_metadata()]
    if STREAM["down"]:
        import grpc
        await context.abort(grpc.StatusCode.UNAVAILABLE, "down")
    STREAM["opened"] += 1
    size, options = 0, None
    async for r in requests:
        kind = r.WhichOneof("Event")
        if kind == "session_options":
            options = r.session_options
            assert options.eou_classifier.WhichOneof("Classifier") == "external_classifier" and options.recognition_model.audio_format.raw_audio.sample_rate_hertz == 16000
        elif kind == "chunk":
            size += len(r.chunk.data)
        elif kind == "eou" and not STREAM["deaf"]:
            text = ""
            if size > 3200:
                STREAM["heard"].append(round(size / 32000, 2))
                n = len(STREAM["heard"])
                if STREAM["cut"] == n:      # обрыв посреди разговора
                    return
                text = STREAM["text"](n) if callable(STREAM["text"]) else STREAM["text"]
            size = 0
            raw, nice = text if isinstance(text, tuple) else (text, text[:1].upper() + text[1:] + "." * bool(text))
            alt = lambda x: p.AlternativeUpdate(alternatives=[p.Alternative(text=x)])      # noqa: E731
            yield p.StreamingResponse(final=alt(raw))
            yield p.StreamingResponse(final_refinement=p.FinalRefinement(normalized_text=alt(nice)))
            yield p.StreamingResponse(eou_update=p.EouUpdate(time_ms=1))


async def stream_server(port):
    import grpc
    from app import stt_v3_pb2 as p, stream
    server = grpc.aio.server()
    method = stream.METHOD.split("/")
    server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(method[1], {method[2]: grpc.stream_stream_rpc_method_handler(
        flow, request_deserializer=p.StreamingRequest.FromString, response_serializer=p.StreamingResponse.SerializeToString)}),))
    server.add_insecure_port(f"127.0.0.1:{port}")
    await server.start()
    return server


def plain(writer, code, text, kind=b"application/json"):
    writer.write(b"HTTP/1.1 %d X\r\nConnection: close\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n" % (code, kind, len(text)) + text)


async def listing(head, service, writer):
    """Списки голосов аккаунта. Без ключа сервисы отвечают отказом."""
    out = {"cartesia": {"data": [{"id": "c-1", "name": "Светлана", "gender": "feminine", "tagline": "Тёплый голос"}], "has_more": False},
           "inworld": {"voices": [{"voiceId": "Nikolai", "displayName": "Nikolai", "gender": "male", "description": "Low", "langCode": "RU_RU"}]},
           "fish": {"items": [{"_id": "mine", "title": "Мой голос", "state": "trained", "tags": ["male"]}, {"_id": "raw", "title": "Черновик", "state": "training"}]},
           "v1": {"voices": [{"voice_id": "roger", "name": "Roger", "category": "premade"}, {"voice_id": "own1", "name": "Клон", "category": "cloned", "labels": {"gender": "female"}}]}}.get(service)
    VOICES["lists"] += out is not None
    if out is None:
        plain(writer, 404, b"{}")
    elif "SECRET" not in head:
        plain(writer, 401, b'{"message":"bad key"}')
    else:
        plain(writer, 200, json.dumps(out).encode())
    await writer.drain()


async def direct(service, head, body, writer):
    """Яндекс, Fish Audio, Cartesia, Inworld: у каждого свой вид ответа."""
    VOICES["said"].append({"service": service, "path": head.split(" ")[1], "head": head, "body": body})
    if code := VOICES["fail"].get(service):
        return plain(writer, code, b'{"error":{"message":"no"}}')
    if callable(VOICES.get("wait")):
        await asyncio.sleep(VOICES["wait"](len(VOICES["said"])))
    writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: text/plain\r\n\r\n")
    pcm = tone(VOICES.get("ms", 1000), freq=550)
    pcm = bytes(VOICES.get("edges", 0) * 48) + pcm + bytes(VOICES.get("edges", 0) * 48)      # тишина по краям, как у Яндекса
    parts = [base64.b64encode(pcm[i:i + 9600]).decode() for i in range(0, len(pcm), 9600)]
    if service == "fish":
        out = pcm
    elif service == "yandex":
        out = "\n".join(json.dumps({"result": {"audioChunk": {"data": p}, "startMs": "0"}}) for p in parts).encode()
    elif service == "cartesia":
        out = "".join(f"event: chunk\ndata: {json.dumps({'type': 'chunk', 'done': False, 'data': p})}\n\n" for p in parts).encode() + b'data: {"type":"done","done":true}\n\n'
    else:
        out = "\n".join(json.dumps({"result": {"audioContent": p, "usage": {"processedCharactersCount": 5}}}) for p in parts).encode()
    for i in range(0, len(out), 7001):      # сообщения рвутся где попало, как в настоящей сети
        writer.write(out[i:i + 7001])
        await writer.drain()
        await asyncio.sleep(0.002)


async def tunnel(head, body, writer):
    """AITUNNEL: цена и остаток приходят в заголовках ответа."""
    assert "SECRET-T" in head and body["response_format"] == "pcm"
    if TUNNEL["fail"]:
        err = b'{"error":{"message":"no money"}}'
        return writer.write(b"HTTP/1.1 %d X\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % (TUNNEL["fail"], len(err)) + err)
    cost = len(body["input"]) * {"eleven-v4-turbo": 8000, "qwen-audio-3.1-tts-plus": 6000, "gpt-4o-mini-tts": 3000}[body["model"]] / 1e6
    TUNNEL["said"].append(body)
    TUNNEL["balance"] -= cost
    money = "X-AITunnel-Cost-Pending: true\r\n" if TUNNEL["pending"] else f"cost-rub: {cost}\r\nbalance: {TUNNEL['balance']}\r\n"
    writer.write(f"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: audio/pcm\r\n{money}\r\n".encode())
    pcm = tone(2000, freq=660)
    for i in range(0, len(pcm), 4801):
        writer.write(pcm[i:i + 4801])
        await writer.drain()
        await asyncio.sleep(0.01)


async def serve(gport, eport, sport=0):
    ears = await stream_server(sport) if sport else None      # noqa: F841
    async with websockets.serve(gemini, "127.0.0.1", gport):
        async with await asyncio.start_server(eleven, "127.0.0.1", eport):
            await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(serve(9801, 9802))
