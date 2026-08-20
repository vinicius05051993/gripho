import requests
from datetime import datetime, timedelta, timezone
import os
import time
import json
from pathlib import Path
import tools.opensearch as opensearch

API_URL = os.getenv("CHATVOLT_API_URL")
TOKEN = os.getenv("CHATVOLT_API_KEY")

HEADERS = {
    "Authorization": f"Bearer {TOKEN}"
}

LOG_FILE = "logs/chatvolt_conversations.jsonl"

REQUEST_TIMEOUT = 15
THROTTLE_SECONDS = 0.05
MESSAGE_SIZE_LIMIT = 500_000
SEND_LIMIT = 100

days = 700

session = requests.Session()
session.headers.update(HEADERS)

# Cache em memória para evitar duplicidade no mesmo run
LOGGED_IDS = set()

def load_logged_ids():
    ids = set()
    if not os.path.exists(LOG_FILE):
        return ids

    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
                item_id = item.get("id") if isinstance(item, dict) else None
                if item_id:
                    ids.add(item_id)
            except Exception:
                continue
    return ids

def retry(func, max_attempts=5, delay=2):
    for attempt in range(1, max_attempts + 1):
        try:
            return func()
        except Exception as e:
            print(f"[RETRY] tentativa {attempt} falhou: {e}")

            if attempt == max_attempts:
                raise

            time.sleep(delay * attempt)


def throttle(start_time):
    elapsed = time.time() - start_time
    if elapsed < THROTTLE_SECONDS:
        time.sleep(THROTTLE_SECONDS - elapsed)

def save_jsonl(data):
    Path("logs").mkdir(exist_ok=True)

    item_id = data.get("id") if isinstance(data, dict) else None
    if item_id and item_id in LOGGED_IDS:
        return  # já registrado, evita duplicado

    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False) + "\n")

    if item_id:
        LOGGED_IDS.add(item_id)

def iter_conversations():
    tz = timezone(timedelta(hours=-3))
    now = datetime.now(tz)

    # Itera 1 dia por vez, do mais recente para o mais antigo,
    # cobrindo o intervalo [hoje - days, hoje].
    for offset in range(days):
        end_date = now - timedelta(days=offset)
        start_date = now - timedelta(days=offset + 1)

        #`${apiUrl}/conversation?agentId=0123&createdAt=2024-11-01 00:00:00&status=RESOLVED`
        url = (
            f"{API_URL}/conversation"
            f"?createdAt={start_date.isoformat()}"
            f"&endDate={end_date.isoformat()}"
            f"&limit=100"
        )
        print(f"\n[FETCH] {start_date.date()} -> {end_date.date()}")

        try:
            response = retry(
                lambda: session.get(url, timeout=REQUEST_TIMEOUT)
            )

            response.raise_for_status()

            conversations = response.json()

        except Exception as e:
            print(f"[ERRO] {e}")
            continue

        if not conversations:
            print(f"[VAZIO] nenhuma conversa em {start_date.date()} -> {end_date.date()}")
            continue

        print(f"[OK] {len(conversations)} conversa(s) em {start_date.date()} -> {end_date.date()}")

        for conv in conversations:
            yield conv

def get_messages(conversation_id, count=999):

    url = f"{API_URL}/conversation/{conversation_id}/messages/{count}"

    response = retry(
        lambda: session.get(url, timeout=REQUEST_TIMEOUT)
    )

    if response.status_code != 200:
        print(f"[WARN] erro mensagens {conversation_id}")
        return []

    data = response.json()
    return data.get("messages", [])

def build_message_string(messages):

    size = 0
    parts = []

    for msg in messages:
        text = msg.get("text", "")

        size += len(text)

        if size > MESSAGE_SIZE_LIMIT:
            break

        parts.append(text)

    return " - ".join(parts)

def format_contexts(contexts):
    if not contexts:
        return ""

    # Junta os campos "context" em texto legível
    parts = []
    for item in contexts:
        if isinstance(item, dict):
            txt = item.get("context", "")
        else:
            txt = str(item)

        txt = txt.replace("\n", " ").strip()
        if txt:
            parts.append(txt)

    return " | ".join(parts)

def extract_participant_email(participants):
    """
    Extrai o primeiro email de participantsContacts.
    Aceita tanto lista de dicts quanto dict único.
    """
    if not participants:
        return None

    # Caso seja uma lista, pega o primeiro item com email
    if isinstance(participants, list):
        for item in participants:
            if isinstance(item, dict) and item.get("email"):
                return item.get("email")
        return None

    # Caso seja um dict único
    if isinstance(participants, dict):
        return participants.get("email")

    return None

def build_payload(conversation, messages):

    updated_at = conversation.get("updatedAt")

    print("___conversation updated at: " + str(updated_at))

    contexts = conversation.get("conversationContexts", [])

    return {
        "id": conversation.get("id"),
        "titleConversation": conversation.get("title"),
        "context": format_contexts(contexts),
        "messages": build_message_string(messages),
        "lastActivityAt": (
            int(
                datetime.fromisoformat(
                    updated_at.replace("Z", "+00:00")
                ).timestamp() * 1000
            )
            if updated_at else None
        ),
        "updatedAt": updated_at,
        "agentId": conversation.get("agentId"),
        "status": conversation.get("status"),
        "createdAt": conversation.get("createdAt"),
        "participantsContacts": extract_participant_email(conversation.get("participantsContacts")),
    }

def send_to_external(payload):

    print(f"[SEND] {payload['id']}")

    retry(
        lambda: opensearch.sendChatvoltConversations(
            payload
        )
    )

    save_jsonl(payload)

def run_ingestor():

    print(" - Iniciando ingestor de conversas do ChatVolt - ")

    processed = 0
    skipped = 0
    found = 0

    # Garante cache de IDs mesmo se run_ingestor for chamado diretamente
    if not LOGGED_IDS:
        LOGGED_IDS.update(load_logged_ids())

    print(f"[INFO] IDs já salvos no LOGGED_IDS: {len(LOGGED_IDS)}")

    for conversation in iter_conversations():

        found += 1
        start = time.time()

        conv_id = conversation.get("id")

        if conv_id and conv_id in LOGGED_IDS:
            skipped += 1
            print(f"[PULANDO] já registrada: {conv_id} (skipped {skipped})")
            continue

        try:
            print(f"[PROCESSANDO] {conv_id}")

            print(conversation)

            messages = get_messages(conv_id)

            payload = build_payload(conversation, messages)

            send_to_external(payload)

            processed += 1

        except Exception as e:
            print(f"[ERRO CONVERSA] {conv_id}: {e}")
            continue

        throttle(start)

        if processed >= SEND_LIMIT:
            print(f"[LIMITE] Atingido limite de {SEND_LIMIT} envios por execução. Encerrando loop.")
            break

    print(f"\n[INFO] Conversas encontradas na ChatVolt: {found}")
    print(f"[INFO] Conversas já salvas no LOGGED_IDS (puladas): {skipped}")
    print(f"✅ Finalizado. Processadas: {processed} | Puladas: {skipped}")


if __name__ == "__main__":
    LOGGED_IDS.update(load_logged_ids())
    run_ingestor()