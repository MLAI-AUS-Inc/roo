"""Import a small, reviewed public snapshot from the MLAI website.

Run from a trusted host with CONTEXT_INGEST_API_KEY and CONTEXT_READ_API_KEY set.
The target defaults to the Company Context port bound to the VM's loopback.
"""
import hashlib
import json
import os
import time
import urllib.error
import urllib.request


BASE = os.environ.get("COMPANY_CONTEXT_IMPORT_URL", "http://127.0.0.1:8090").rstrip("/")
INGEST_KEY = os.environ["CONTEXT_INGEST_API_KEY"]
READ_KEY = os.environ["CONTEXT_READ_API_KEY"]
DOCUMENTS = [
    ("MLAI purpose and community", "Source: https://mlai.au/\n"
     "MLAI stands for Machine Learning and Artificial Intelligence. MLAI describes itself "
     "as a not-for-profit volunteer community that helps Australian founders bring startup "
     "ideas to life using AI. The website states a goal of backing 1,000 Australian "
     "startups by 2030."),
    ("MLAI Founder Tools", "Source: https://mlai.au/\n"
     "MLAI Founder Tools include Vibe Coding, hands-on AI coding from idea to MVP; "
     "Vibe Marketing, using AI to help customers discover content; Vibe Raising, "
     "sharing monthly updates for possible investor introductions; and Vibe Coworking, "
     "free coworking for MLAI volunteers across Australian capitals."),
    ("MLAI Studio", "Source: https://mlai.au/\n"
     "MLAI Studio matches vetted Australian AI builders with paid startup projects. "
     "The website lists AI, automation, MVPs, integrations and product work as examples."),
]


def request(path, key, payload=None, idempotency=None):
    headers = {"Authorization": "Bearer " + key}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    if idempotency:
        headers["Idempotency-Key"] = idempotency
    req = urllib.request.Request(BASE + path, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response)


def main():
    document_ids = []
    for title, content in DOCUMENTS:
        body = {"title": title, "content": content}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        doc = request("/v1/documents", INGEST_KEY, body, "mlai-website-" + digest)
        document_ids.append(doc["id"])
        if doc["status"] in {"draft", "failed"}:
            request("/v1/documents/" + doc["id"] + "/publish", INGEST_KEY,
                    {"confirm_public": True})
        print(f"Submitted {title}", flush=True)

    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        published = {doc["id"] for doc in request("/v1/documents", READ_KEY)["items"]}
        if set(document_ids) <= published:
            print(f"Verified {len(document_ids)} published documents")
            return
        time.sleep(10)
    raise SystemExit("Import did not finish within 10 minutes; inspect ingestion status.")


if __name__ == "__main__":
    main()
