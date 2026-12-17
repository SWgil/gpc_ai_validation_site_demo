// 화면의 동작을 브라우저 없이 확인한다. node에 들어 있는 테스트 실행기를 쓰므로 설치할 것이 없다.
//
//   node --test "tests/js/*.test.mjs"
//
// 화면 코드(app/static/logic.mjs)는 fetch와 시계를 바깥에서 받는다. 여기서는 가짜 서버와 가짜 시계를 끼운다.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  CheckError,
  DEFAULT_CONFIG,
  EXAMPLES,
  binomialTail,
  checkImage,
  describeC2pa,
  describeResult,
  fileProblem,
  formatBytes,
  formatProbability,
  formatTime,
  loadConfig,
  requiredMatches,
  typeLabel,
} from '../../app/static/logic.mjs';

const UPLOAD_URL = 'https://storage.googleapis.com/bucket/uploads/abc?X-Goog-Signature=fake';
const FOUND = {
  detected: true, message: 1234, matched_bits: 48, total_bits: 48, bit_accuracy: 1, p_value: 3.55e-15,
  threshold: 1e-6, method: 'blind-watermark 0.4.4 (DWT-DCT-SVD)', image: { width: 640, height: 480 },
};
const NOT_FOUND = { ...FOUND, detected: false, message: null, matched_bits: 25, bit_accuracy: 0.5208, p_value: 0.4427 };

/** 브라우저가 건네는 것과 같은 File. 내용은 0으로 채운다. */
function file({ name = 'photo.png', type = 'image/png', size = 2048 } = {}) {
  return new File([new Uint8Array(size)], name, { type });
}

function json(status, body, headers = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (name) => headers[name.toLowerCase()] ?? null },
    json: async () => body,
  };
}

/** 정해 둔 응답을 차례로 돌려주는 가짜 서버. 받은 요청은 calls에 남긴다. */
function fakeServer(handlers) {
  const calls = [];
  const fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method ?? 'GET', headers: options.headers ?? {}, body: options.body });
    for (const [prefix, respond] of Object.entries(handlers)) {
      if (url.startsWith(prefix)) return respond(url, options, calls);
    }
    throw new Error(`테스트가 예상하지 못한 요청: ${url}`);
  };
  return { fetch, calls };
}

/** 기다리는 대신 시계만 앞으로 돌리는 가짜 sleep. */
function fakeClock() {
  let time = 0;
  const waits = [];
  return {
    now: () => time,
    sleep: async (ms) => { waits.push(ms); time += ms; },
    waits,
  };
}

function uploadStarted() {
  return json(201, {
    job_id: 'a'.repeat(32),
    status: 'pending',
    upload: { method: 'PUT', url: UPLOAD_URL, headers: { 'Content-Type': 'image/png', 'x-goog-content-length-range': '0,10485760' } },
    result_url: `/v1/jobs/${'a'.repeat(32)}`,
  });
}

function jobAnswers(...answers) {
  let index = 0;
  return () => json(200, answers[Math.min(index++, answers.length - 1)]);
}

const BUCKET_ON = { ...DEFAULT_CONFIG, upload_flow: true };

// --- 버킷을 거치는 흐름 (2단계 업로드 흐름) --------------------------------------

test('업로드 흐름이 켜져 있으면 주소를 받아 버킷에 올리고 결과를 기다린다', async () => {
  const stages = [];
  const clock = fakeClock();
  const picked = file();
  const server = fakeServer({
    '/v1/uploads': uploadStarted,
    [UPLOAD_URL]: () => json(200, {}),
    '/v1/jobs/': jobAnswers({ status: 'pending' }, { status: 'pending' }, { status: 'done', result: FOUND }),
  });

  const outcome = await checkImage(picked, { config: BUCKET_ON, fetch: server.fetch, ...clock, onStage: (s) => stages.push(s) });

  assert.deepEqual(outcome, { result: FOUND, route: 'bucket' });
  assert.deepEqual(stages, ['request-url', 'upload', 'wait']);
  const [start, put, ...polls] = server.calls;
  assert.equal(start.url, '/v1/uploads');
  assert.equal(start.method, 'POST');
  assert.deepEqual(JSON.parse(start.body), { content_type: 'image/png' });
  // 받은 주소로, 받은 헤더를 그대로 붙여, 파일 자체를 올린다. 헤더가 다르면 서명이 맞지 않는다.
  assert.equal(put.url, UPLOAD_URL);
  assert.equal(put.method, 'PUT');
  assert.deepEqual(put.headers, { 'Content-Type': 'image/png', 'x-goog-content-length-range': '0,10485760' });
  assert.equal(put.body, picked);
  assert.equal(polls.length, 3);
  assert.ok(polls.every((call) => call.url === `/v1/jobs/${'a'.repeat(32)}` && call.method === 'GET'));
});

test('결과를 기다리는 간격은 조금씩 늘어나고 3초를 넘지 않는다', async () => {
  const clock = fakeClock();
  const pending = Array.from({ length: 12 }, () => ({ status: 'pending' }));
  const server = fakeServer({
    '/v1/uploads': uploadStarted,
    [UPLOAD_URL]: () => json(200, {}),
    '/v1/jobs/': jobAnswers(...pending, { status: 'done', result: NOT_FOUND }),
  });

  await checkImage(file(), { config: BUCKET_ON, fetch: server.fetch, ...clock });

  assert.equal(clock.waits[0], 500);
  assert.ok(clock.waits.every((ms, i) => i === 0 || ms >= clock.waits[i - 1]));
  assert.equal(Math.max(...clock.waits), 3000);
});

test('작업이 failed로 끝나면 서버가 적어 둔 이유를 보여 준다', async () => {
  const server = fakeServer({
    '/v1/uploads': uploadStarted,
    [UPLOAD_URL]: () => json(200, {}),
    '/v1/jobs/': jobAnswers({ status: 'failed', error: '이미지 파일을 읽을 수 없습니다' }),
  });

  await assert.rejects(
    checkImage(file(), { config: BUCKET_ON, fetch: server.fetch, ...fakeClock() }),
    (error) => error instanceof CheckError && error.message === '이미지 파일을 읽을 수 없습니다',
  );
});

test('결과가 끝내 오지 않으면 60초 뒤에 그만 기다린다', async () => {
  const clock = fakeClock();
  const server = fakeServer({
    '/v1/uploads': uploadStarted,
    [UPLOAD_URL]: () => json(200, {}),
    '/v1/jobs/': jobAnswers({ status: 'pending' }),
  });

  await assert.rejects(
    checkImage(file(), { config: BUCKET_ON, fetch: server.fetch, ...clock }),
    (error) => error instanceof CheckError && /오래 걸리고/.test(error.message),
  );
  assert.ok(clock.now() >= 60_000 && clock.now() < 66_000);
});

test('결과 조회가 호출 제한에 걸리면 알려 준 만큼 쉬었다가 이어서 기다린다', async () => {
  const clock = fakeClock();
  let asked = 0;
  const server = fakeServer({
    '/v1/uploads': uploadStarted,
    [UPLOAD_URL]: () => json(200, {}),
    '/v1/jobs/': () => (asked++ === 0
      ? json(429, { detail: '요청이 너무 많습니다. 4초 뒤에 다시 시도해 주세요' }, { 'retry-after': '4' })
      : json(200, { status: 'done', result: FOUND })),
  });

  const outcome = await checkImage(file(), { config: BUCKET_ON, fetch: server.fetch, ...clock });

  assert.equal(outcome.result, FOUND);
  assert.ok(clock.waits.includes(4000));
});

test('업로드 주소를 받지 못하면(하루 상한 등) 서버의 안내를 그대로 보여 준다', async () => {
  const server = fakeServer({
    '/v1/uploads': () => json(429, { detail: '오늘 받을 수 있는 업로드 수를 넘었습니다. 내일(UTC 기준) 다시 시도해 주세요' }),
  });

  await assert.rejects(
    checkImage(file(), { config: BUCKET_ON, fetch: server.fetch, ...fakeClock() }),
    (error) => error instanceof CheckError && error.message.startsWith('오늘 받을 수 있는 업로드 수를 넘었습니다'),
  );
  assert.equal(server.calls.length, 1); // 버킷에도, 직접 검사에도 가지 않았다
});

test('버킷이 파일을 거절하면(크기 초과, 만료) 이유에 맞는 안내를 보여 준다', async () => {
  for (const [status, pattern] of [[400, /너무 큽니다/], [403, /만료/], [500, /올리지 못했습니다/]]) {
    const server = fakeServer({ '/v1/uploads': uploadStarted, [UPLOAD_URL]: () => json(status, {}) });

    await assert.rejects(
      checkImage(file(), { config: BUCKET_ON, fetch: server.fetch, ...fakeClock() }),
      (error) => error instanceof CheckError && pattern.test(error.message),
      `상태 코드 ${status}`,
    );
  }
});

// --- 버킷에 닿지 못할 때와 업로드 흐름이 꺼져 있을 때 ------------------------------

test('버킷으로 가는 요청이 브라우저에서 막히면(CORS 미설정 등) 서버로 직접 보내 검사한다', async () => {
  const stages = [];
  const picked = file();
  const server = fakeServer({
    '/v1/uploads': uploadStarted,
    [UPLOAD_URL]: () => { throw new TypeError('Failed to fetch'); },
    '/v1/detect': () => json(200, FOUND),
  });

  const outcome = await checkImage(picked, { config: BUCKET_ON, fetch: server.fetch, ...fakeClock(), onStage: (s) => stages.push(s) });

  assert.deepEqual(outcome, { result: FOUND, route: 'direct' });
  assert.deepEqual(stages, ['request-url', 'upload', 'direct']);
  const detect = server.calls.at(-1);
  assert.equal(detect.method, 'POST');
  assert.equal(detect.body.get('image').size, picked.size);
});

test('업로드 흐름이 꺼져 있으면 처음부터 서버로 직접 보낸다', async () => {
  const stages = [];
  const server = fakeServer({ '/v1/detect': () => json(200, NOT_FOUND) });

  const outcome = await checkImage(file(), { config: DEFAULT_CONFIG, fetch: server.fetch, ...fakeClock(), onStage: (s) => stages.push(s) });

  assert.deepEqual(outcome, { result: NOT_FOUND, route: 'direct' });
  assert.deepEqual(stages, ['direct']);
  assert.deepEqual(server.calls.map((call) => call.url), ['/v1/detect']);
});

test('서버가 요청을 거절하면 서버의 안내 문구를 보여 준다', async () => {
  const cases = [
    [400, { detail: '지원하지 않는 이미지 형식입니다. PNG, JPEG, WebP만 받습니다' }, /^지원하지 않는 이미지 형식입니다/],
    [413, { detail: '이미지가 너무 큽니다(4000x4000). 최대 4194304화소까지 받습니다' }, /^이미지가 너무 큽니다/],
    [429, { detail: '요청이 너무 많습니다. 12초 뒤에 다시 시도해 주세요' }, /12초 뒤/],
    [422, { detail: [{ loc: ['body', 'image'], msg: 'Field required' }] }, /요청을 처리할 수 없습니다/],
    [500, { detail: 'Internal Server Error' }, /서버에 문제가/],
    [503, { detail: '무언가 꺼져 있음' }, /서버에 문제가/],
  ];
  for (const [status, body, pattern] of cases) {
    const server = fakeServer({ '/v1/detect': () => json(status, body) });

    await assert.rejects(
      checkImage(file(), { config: DEFAULT_CONFIG, fetch: server.fetch, ...fakeClock() }),
      (error) => error instanceof CheckError && pattern.test(error.message),
      `상태 코드 ${status}`,
    );
  }
});

test('서버에 닿지 못하면 연결을 확인하라고 안내한다', async () => {
  const server = fakeServer({ '/v1/detect': () => { throw new TypeError('Failed to fetch'); } });

  await assert.rejects(
    checkImage(file(), { config: DEFAULT_CONFIG, fetch: server.fetch, ...fakeClock() }),
    (error) => error instanceof CheckError && /연결/.test(error.message),
  );
});

test('취소하면 직접 검사로 넘어가지 않고 그대로 멈춘다', async () => {
  const controller = new AbortController();
  const server = fakeServer({
    '/v1/uploads': uploadStarted,
    [UPLOAD_URL]: () => {
      controller.abort();
      throw new DOMException('The operation was aborted.', 'AbortError');
    },
    '/v1/detect': () => json(200, FOUND),
  });

  await assert.rejects(
    checkImage(file(), { config: BUCKET_ON, fetch: server.fetch, ...fakeClock(), signal: controller.signal }),
    (error) => error.name === 'AbortError',
  );
  assert.ok(!server.calls.some((call) => call.url === '/v1/detect'));
});

// --- 올리기 전에 걸러 내기 -------------------------------------------------------

test('받는 형식이 아니거나 너무 큰 파일은 올리기 전에 알려 준다', () => {
  assert.equal(fileProblem(file(), DEFAULT_CONFIG), null);
  assert.match(fileProblem(file({ type: 'image/gif' }), DEFAULT_CONFIG), /PNG, JPEG, WebP/);
  assert.match(fileProblem(file({ type: '' }), DEFAULT_CONFIG), /PNG, JPEG, WebP/);
  assert.match(fileProblem(file({ size: 0 }), DEFAULT_CONFIG), /빈 파일/);
  assert.match(fileProblem(file({ size: 11 * 1024 * 1024 }), DEFAULT_CONFIG), /11MB.*최대 10MB/);
  assert.equal(fileProblem(file({ size: 10 * 1024 * 1024 }), DEFAULT_CONFIG), null); // 한도와 같으면 받는다
});

test('서버가 알려 준 한도를 쓰고, 설정을 못 받으면 기본값으로 돈다', async () => {
  const served = { ...DEFAULT_CONFIG, upload_flow: true, max_upload_bytes: 4096 };

  assert.deepEqual(await loadConfig(async () => json(200, served)), served);
  assert.deepEqual(await loadConfig(async () => json(429, { detail: '요청이 너무 많습니다' })), DEFAULT_CONFIG);
  assert.deepEqual(await loadConfig(async () => { throw new TypeError('Failed to fetch'); }), DEFAULT_CONFIG);
});

// --- 결과를 사람이 읽는 말로 -----------------------------------------------------

test('검출 기준은 서버의 판정 규칙과 같다: 48비트 중 41비트 이상', () => {
  assert.equal(requiredMatches(48, 1e-6), 41);
  assert.ok(binomialTail(41, 48) < 1e-6);
  assert.ok(binomialTail(40, 48) >= 1e-6);
  assert.equal(binomialTail(0, 48), 1);
  assert.ok(Math.abs(binomialTail(48, 48) - 3.55e-15) < 1e-17);
});

test('검출된 결과는 검출됐다고 말하고 담긴 숫자를 보여 준다', () => {
  const view = describeResult(FOUND, 'bucket');
  const rows = Object.fromEntries(view.rows.map((row) => [row.label, row.value]));

  assert.equal(view.tone, 'found');
  assert.equal(view.title, '워터마크가 검출되었습니다');
  assert.equal(view.matched, 48);
  assert.equal(view.total, 48);
  assert.equal(view.required, 41);
  assert.equal(rows['일치한 서명 비트'], '48 / 48 (100%)');
  assert.equal(rows['검출 기준'], '48비트 중 41비트 이상');
  assert.equal(rows['우연히 이만큼 맞을 확률'], '3.6 × 10⁻¹⁵');
  assert.equal(rows['담긴 숫자'], '1234');
  assert.equal(rows['이미지 크기'], '640 × 480');
  assert.match(rows['처리 경로'], /저장소/);
});

test('찾지 못한 결과는 "없다"고 단정하지 않고, 담긴 숫자를 보여 주지 않는다', () => {
  const view = describeResult(NOT_FOUND, 'direct');
  const labels = view.rows.map((row) => row.label);

  assert.equal(view.tone, 'none');
  assert.equal(view.title, '워터마크를 찾지 못했습니다');
  assert.match(view.summary, /크기를 바꾸거나|읽지 못/);
  assert.ok(!labels.includes('담긴 숫자'));
  assert.equal(view.rows.find((row) => row.label === '일치한 서명 비트').value, '25 / 48 (52%)');
  assert.match(view.rows.find((row) => row.label === '처리 경로').value, /직접/);
});

test('서명이 일부만 맞은 검출 결과에는 담긴 숫자가 틀릴 수 있다고 덧붙인다', () => {
  const partial = { ...FOUND, matched_bits: 43, bit_accuracy: 0.8958, p_value: 1.2e-8 };

  const number = describeResult(partial, 'direct').rows.find((row) => row.label === '담긴 숫자');

  assert.match(number.hint, /틀렸을 수/);
  assert.equal(describeResult(FOUND, 'direct').rows.find((row) => row.label === '담긴 숫자').hint, undefined);
});

test('확률은 크면 퍼센트로, 아주 작으면 10의 거듭제곱으로 적는다', () => {
  assert.equal(formatProbability(0.4427), '44%');
  assert.equal(formatProbability(1), '100%');
  assert.equal(formatProbability(0.0042), '0.42%');
  assert.equal(formatProbability(1e-6), '1 × 10⁻⁶');
  assert.equal(formatProbability(3.55e-15), '3.6 × 10⁻¹⁵');
  assert.equal(formatProbability(0), '0');
});

test('파일 크기와 형식을 읽기 쉽게 적는다', () => {
  assert.equal(formatBytes(512), '512B');
  assert.equal(formatBytes(372_736), '364KB');
  assert.equal(formatBytes(1_258_291), '1.2MB');
  assert.equal(formatBytes(10 * 1024 * 1024), '10MB');
  assert.equal(typeLabel('image/png'), 'PNG');
  assert.equal(typeLabel('image/jpeg'), 'JPEG');
  assert.equal(typeLabel('image/webp'), 'WebP');
});

test('예시 결과는 실제 결과와 같은 모양이라 같은 화면으로 그려진다', () => {
  assert.equal(describeResult(EXAMPLES.found.result, 'example').tone, 'found');
  assert.equal(describeResult(EXAMPLES.none.result, 'example').tone, 'none');
  // 서버는 5단계부터 워터마크 결과 옆에 c2pa를 함께 준다. 예시도 같은 모양이다.
  const shape = [...Object.keys(FOUND), 'c2pa'].sort();
  assert.deepEqual(Object.keys(EXAMPLES.found.result).sort(), shape);
  assert.deepEqual(Object.keys(EXAMPLES.none.result).sort(), shape);
  assert.equal(describeC2pa(EXAMPLES.found.result.c2pa).tone, 'none');
  assert.equal(describeC2pa(EXAMPLES.none.result.c2pa).tone, 'trusted');
  assert.deepEqual(Object.keys(EXAMPLES.none.result.c2pa).sort(), Object.keys(C2PA_TRUSTED).sort());
  // 예시의 숫자도 서로 맞아야 한다. 틀린 숫자가 적힌 예시는 잘못 가르친다.
  for (const { result } of Object.values(EXAMPLES)) {
    assert.ok(Math.abs(result.p_value - binomialTail(result.matched_bits, result.total_bits)) / result.p_value < 0.01);
    assert.equal(result.detected, result.p_value < result.threshold);
  }
  assert.match(describeResult(EXAMPLES.found.result, 'example').rows.at(-1).value, /예시/);
});

// --- C2PA 검증 결과 -------------------------------------------------------------

// 서버(app/c2pa_check.py)가 주는 것과 같은 모양.
const C2PA_TRUSTED = {
  status: 'trusted', trust_list: 'c2pa',
  signer: { issuer: '어느 회사', common_name: '어느 회사 서명 인증서', algorithm: 'Es256', signed_at: '2026-12-01T03:20:00+00:00' },
  claim_generator: '어느 생성 도구 2.1', title: null,
  actions: ['c2pa.created'], digital_source_types: ['trainedAlgorithmicMedia'], ai_generated: true,
  ingredient_count: 0, manifest_count: 1, issues: [], method: 'c2pa-python 0.39.1',
};

function row(view, label) {
  return view.rows.find((item) => item.label === label);
}

test('C2PA 정보가 없는 결과에는 칸을 그리지 않는다', () => {
  // 검증을 끈 서버의 결과, 이 기능이 생기기 전에 저장된 결과가 이렇다.
  assert.equal(describeC2pa(undefined), null);
  assert.equal(describeC2pa(null), null);
  assert.equal(describeC2pa({}), null);
});

test('자격 증명이 없으면 없다고 알리되, AI가 아니라는 뜻은 아니라고 덧붙인다', () => {
  const view = describeC2pa({ status: 'none', method: 'c2pa-python 0.39.1' });

  assert.equal(view.tone, 'none');
  assert.equal(view.label, '정보 없음');
  assert.match(view.summary, /AI가 만들지 않았다고 볼 수는 없습니다/);
  assert.deepEqual(view.rows, [{ label: '검증 방식', value: 'c2pa-python 0.39.1' }]);
});

test('신뢰 목록에 있는 서명자의 서명은 확인됨으로 보여 주고, 무엇이 적혀 있는지 풀어 쓴다', () => {
  const view = describeC2pa(C2PA_TRUSTED);

  assert.equal(view.tone, 'trusted');
  assert.equal(view.label, '확인됨');
  assert.match(view.summary, /어느 회사의 인증서로 서명됐고/);
  assert.match(view.summary, /AI가 만든 이미지라고 적혀 있습니다/);
  // 적힌 내용이 사실이라고 이 서비스가 보증하는 것은 아니다.
  assert.match(view.summary, /사실인지 확인한 것은 아닙니다/);
  assert.equal(row(view, '서명자').value, '어느 회사 · 어느 회사 서명 인증서');
  assert.equal(row(view, '신뢰 목록').value, 'C2PA 공식 신뢰 목록');
  assert.equal(row(view, '서명 시각').value, '2026-12-01 03:20 (UTC)');
  assert.equal(row(view, '기록을 만든 도구').value, '어느 생성 도구 2.1');
  assert.equal(row(view, '출처 유형').value, 'AI가 생성');
  assert.equal(row(view, '작업 기록').value, '새로 만듦');
  assert.equal(row(view, '재료로 쓴 파일'), undefined);
  assert.equal(view.rows.at(-1).value, 'c2pa-python 0.39.1');
});

test('임시 목록으로 믿게 된 서명자는 그 목록 이름으로 구분해 보여 준다', () => {
  const view = describeC2pa({ ...C2PA_TRUSTED, trust_list: 'interim' });

  assert.equal(view.tone, 'trusted');
  assert.match(row(view, '신뢰 목록').value, /^임시 신뢰 목록/);
});

test('서명은 맞지만 목록에 없는 서명자는 확인됨이라고 하지 않는다', () => {
  const view = describeC2pa({ ...C2PA_TRUSTED, status: 'valid', trust_list: null });

  assert.equal(view.tone, 'valid');
  assert.equal(view.label, '서명자 미확인');
  assert.match(view.title, /서명자를 확인할 수 없습니다/);
  assert.match(view.summary, /누구나 만들어 서명할 수 있으므로/);
  assert.equal(row(view, '신뢰 목록').value, '목록에 없음');
  // AI라고 적혀 있다는 사실은 전하되, 보증되지 않은 내용이라는 말이 앞에 온다.
  assert.match(view.summary, /알 수 없습니다\. 기록에는 AI가 만든 이미지라고 적혀 있습니다/);
});

test('서명 뒤에 이미지가 바뀌었으면 검증 실패이고, 무엇이 걸렸는지 말로 알려 준다', () => {
  const view = describeC2pa({
    ...C2PA_TRUSTED,
    status: 'invalid',
    trust_list: null,
    issues: [{ code: 'assertion.dataHash.mismatch', explanation: 'asset hash error' }],
  });

  assert.equal(view.tone, 'invalid');
  assert.equal(view.label, '검증 실패');
  assert.match(view.summary, /^서명한 뒤에 이미지 내용이 바뀌었습니다\. 이 파일에 적힌 출처 정보는 믿을 수 없습니다/);
  assert.equal(view.rows[0].label, '검증에서 걸린 것');
  // 검증에 실패한 기록의 "AI가 만들었다"는 말은 요약에 옮기지 않는다.
  assert.doesNotMatch(view.summary, /AI/);
});

test('표에 없는 실패 코드는 코드와 라이브러리의 설명을 그대로 보여 준다', () => {
  const view = describeC2pa({
    ...C2PA_TRUSTED, status: 'invalid', issues: [{ code: 'some.new.code', explanation: 'something failed' }],
  });

  assert.equal(row(view, '검증에서 걸린 것').value, 'some.new.code: something failed');
});

test('기록이 깨져 서명자조차 읽지 못한 경우에도 화면을 그린다', () => {
  const view = describeC2pa({
    status: 'invalid',
    issues: [{ code: 'manifest.unreadable', explanation: 'Decoding: claim could not be converted' }],
    method: 'c2pa-python 0.39.1',
  });

  assert.equal(view.tone, 'invalid');
  assert.match(view.summary, /^자격 증명이 깨져 있어 읽을 수 없습니다/);
  assert.deepEqual(view.rows.map((item) => item.label), ['검증에서 걸린 것', '검증 방식']);
});

test('확인하지 못한 경우는 워터마크 결과와 무관하다고 알린다', () => {
  const failed = describeC2pa({ status: 'unavailable' });
  const remote = describeC2pa({ status: 'unavailable', reason: 'remote_manifest', method: 'c2pa-python 0.39.1' });
  const unknown = describeC2pa({ status: '서버가 나중에 추가한 값' });

  assert.equal(failed.tone, 'unavailable');
  assert.match(failed.summary, /워터마크 결과에는 영향이 없습니다/);
  assert.deepEqual(failed.rows, []);
  assert.match(remote.title, /파일 밖에 있습니다/);
  assert.match(remote.summary, /받으러 가지 않으므로/);
  assert.equal(unknown.tone, 'unavailable');
});

test('타임스탬프가 없거나 이름이 비어 있어도 빈칸 없이 적는다', () => {
  const view = describeC2pa({
    ...C2PA_TRUSTED,
    status: 'valid',
    signer: { issuer: null, common_name: null, algorithm: null, signed_at: null },
    digital_source_types: ['somethingNew'], actions: ['com.example.custom'], ai_generated: false, ingredient_count: 2,
  });

  assert.match(view.summary, /이름이 적히지 않은 서명자/);
  assert.equal(row(view, '서명자').value, '적혀 있지 않음');
  assert.equal(row(view, '서명 시각').value, '타임스탬프 없음');
  // 표에 없는 값은 적힌 그대로 보여 준다.
  assert.equal(row(view, '출처 유형').value, 'somethingNew');
  assert.equal(row(view, '작업 기록').value, 'com.example.custom');
  assert.equal(row(view, '재료로 쓴 파일').value, '2개');
  assert.equal(row(view, '서명 방식'), undefined);
  assert.doesNotMatch(view.summary, /AI/);
});

test('시각은 UTC로 분까지 적고, 읽을 수 없으면 받은 그대로 둔다', () => {
  assert.equal(formatTime('2024-08-06T21:53:37+00:00'), '2024-08-06 21:53 (UTC)');
  assert.equal(formatTime('2026-12-17T16:30:00+09:00'), '2026-12-17 07:30 (UTC)');
  assert.equal(formatTime('언젠가'), '언젠가');
});
