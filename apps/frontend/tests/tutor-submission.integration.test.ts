import assert from "node:assert/strict";
import test from "node:test";
import { beginSubmission, forgetSubmission, readSubmission, submissionOwner, submissionExpired } from "../src/lib/tutor-submission";

function tab() {
  const data = new Map<string, string>();
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => { data.set(key, value); },
    removeItem: (key: string) => { data.delete(key); },
  };
}
const message = { message: "Why does routing depth matter?", thread_id: null, history: [{ role: "user" as const, content: "prior context" }] };
const now = Date.UTC(2026, 11, 3, 12);

test("a transport retry after reload uses the original UUIDv7 and exact request", async () => {
  const storage = tab();
  const owner = await submissionOwner({user_id:"local-test", auth_provider:"local"});
  const a = beginSubmission(storage, owner, message, now);
  assert.match(a.key, /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.equal(Number.parseInt(a.key.replaceAll("-", "").slice(0,12),16),now);
  const recovered = readSubmission(storage, owner)!;
  assert.deepEqual(recovered,a);
  const b = beginSubmission(storage, owner, {...message,thread_id:"different-thread",history:[]}, now+1);
  assert.equal(b.key,a.key);
  assert.deepEqual(b.payload,message);
  forgetSubmission(storage,a.key);
  const c = beginSubmission(storage,owner,message,now);
  assert.notEqual(c.key,a.key);
  forgetSubmission(storage,a.key);
  assert.equal(readSubmission(storage,owner)?.key,c.key);
});

test("a different authenticated owner cannot restore a prior pending draft", async () => {
  const storage=tab();
  const first=await submissionOwner({user_id:"opaque",auth_provider:"local"});
  const other=await submissionOwner({user_id:"opaque",auth_provider:"auth0"});
  assert.notEqual(first,other);
  beginSubmission(storage,first,message,now);
  assert.equal(readSubmission(storage,other),null);
  assert.equal(readSubmission(storage,first),null);
});

test("an expired retry preserves the draft for an explicit new submission", async () => {
  const storage=tab();
  const owner=await submissionOwner({user_id:"opaque",auth_provider:"local"});
  const a=beginSubmission(storage,owner,message,now);
  assert.equal(submissionExpired(a,now+86400000-1),false);
  assert.equal(submissionExpired(a,now+86400000),true);
  assert.throws(()=>beginSubmission(storage,owner,message,now+86400000),/expired/);
  assert.equal(readSubmission(storage,owner),null);
  assert.notEqual(beginSubmission(storage,owner,message,now+86400001).key,a.key);
});

test("failing to save a keyed request stops it before sending", async () => {
  const storage=tab();
  storage.setItem=()=>{throw new Error("storage unavailable");};
  const owner=await submissionOwner({user_id:"opaque",auth_provider:"local"});
  assert.throws(()=>beginSubmission(storage,owner,message,now),/save/);
});


test("the API client and both tutor proxy routes forward exactly one submission", async () => {
  const { NextRequest } = await import("next/server");
  const { POST } = await import("../src/app/api/backend/[...path]/route");
  const { chatWithTeachingAssistant } = await import("../src/lib/api");
  const requestKey = beginSubmission(tab(), await submissionOwner({user_id:"test", auth_provider:"local"}),message,now).key;
  const previousFetch = globalThis.fetch;
  const received: Array<{path:string; key:string | null; body:string | null}> = [];
  globalThis.fetch = async (input, init) => {
    const target = new URL(input instanceof Request ? input.url : input.toString(), "https://example.invalid");
    if (target.pathname === "/health") return Response.json({});
    received.push({path:target.pathname,key:new Headers(init?.headers).get("idempotency-key"),body:String(init?.body)});
    return Response.json({provider:"none",model:"extractive"}, {headers:{"Idempotent-Replayed":"true"}});
  };
  try {
    await chatWithTeachingAssistant(message,requestKey);
    assert.equal(received.length,1);
    assert.equal(received[0].key,requestKey);
    assert.deepEqual(JSON.parse(received[0].body!).history,message.history);
    for (const parts of [["assistant","chat"],["tutor","turns"]]) {
      const body=JSON.stringify({message:message.message});
      const request=new NextRequest("https://example.invalid/api/backend/"+parts.join("/"),{
        method:"POST",headers:{"Content-Type":"application/json","Idempotency-Key":requestKey},body,
      });
      const response=await POST(request,{params:Promise.resolve({path:parts})});
      assert.equal(response.status,200);
      assert.deepEqual(received.at(-1),{path:"/"+parts.join("/"),key:requestKey,body});
      assert.equal(response.headers.get("Idempotent-Replayed"),"true");
    }
    assert.equal(received.length,3);
  } finally { globalThis.fetch=previousFetch; }
});

test("the API client distinguishes terminal and retryable tutor failures", async () => {
  const { chatWithTeachingAssistant } = await import("../src/lib/api");
  const { ApiError } = await import("../src/lib/api-errors");
  const originalFetch = globalThis.fetch;
  try {
    for (const terminal of [true, false]) {
      const headers = new Headers({ "Content-Type": "application/json" });
      if (terminal) headers.set("X-Tutor-Submission-Status", "new-submission-required");
      globalThis.fetch = async () => new Response(JSON.stringify({ detail: "Tutor delivery failed." }), { status: 503, headers });
      await assert.rejects(chatWithTeachingAssistant(message), (error: unknown) =>
        error instanceof ApiError && error.status === 503 && error.requiresNewTutorSubmission === terminal);
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
});
