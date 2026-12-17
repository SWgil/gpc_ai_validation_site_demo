// 워터마크 넣기 화면(/embed)의 동작을 브라우저 없이 확인한다. 설치할 것이 없다.
//
//   node --test "tests/js/*.test.mjs"
//
// 화면 코드(app/static/embed-logic.mjs)는 fetch를 바깥에서 받는다. 여기서는 가짜 서버를 끼운다.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import {
  EmbedError,
  KEY_HEADER,
  MAX_MESSAGE,
  cleanKey,
  dailyLimitNote,
  embedFileProblem,
  embedImage,
  embedMode,
  keyProblem,
  messageProblem,
  outputName,
  parseMessage,
} from '../../app/static/embed-logic.mjs';
import { CheckError, DEFAULT_CONFIG } from '../../app/static/logic.mjs';

const KEY = 'test-key-0123456789abcdef';
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3]);

function file({ name = 'photo.jpg', type = 'image/jpeg', size = 2048 } = {}) {
  return new File([new Uint8Array(size)], name, { type });
}

function headersOf(values) {
  return { get: (name) => values[name.toLowerCase()] ?? null };
}

function png(message = '1234') {
  return {
    ok: true,
    status: 200,
    headers: headersOf({ 'content-type': 'image/png', 'x-watermark-message': message }),
    blob: async () => new Blob([PNG], { type: 'image/png' }),
  };
}

function refused(status, body, headers = {}) {
  return {
    ok: false,
    status,
    headers: headersOf(headers),
    json: async () => {
      if (body === undefined) throw new SyntaxError('JSON이 아님');
      return body;
    },
  };
}

/** 정해 둔 응답을 돌려주고, 받은 요청을 calls에 남기는 가짜 서버. */
function fakeServer(respond) {
  const calls = [];
  const fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method ?? 'GET', headers: options.headers ?? {}, body: options.body });
    return respond(url, options);
  };
  return { fetch, calls };
}

async function failureOf(promise) {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  throw new Error('실패해야 하는데 성공했다');
}

// --- 삽입 요청 -----------------------------------------------------------------

test('이미지와 숫자를 보내고, 키는 헤더에 실어, 워터마크가 든 PNG를 받는다', async () => {
  const server = fakeServer(() => png('1234'));

  const result = await embedImage(file(), { message: 1234, apiKey: KEY, fetch: server.fetch });

  assert.equal(server.calls.length, 1);
  const [call] = server.calls;
  assert.equal(call.url, '/v1/embed');
  assert.equal(call.method, 'POST');
  assert.deepEqual(call.headers, { [KEY_HEADER]: KEY });
  assert.equal(call.body.get('message'), '1234');
  assert.equal(call.body.get('image').name, 'photo.jpg');
  assert.equal(call.body.get('image').size, 2048);

  assert.equal(result.message, 1234);
  assert.equal(result.name, 'photo-watermarked.png');
  assert.equal(result.blob.type, 'image/png');
  assert.equal(result.blob.size, PNG.length);
});

test('키는 헤더로만 간다. 주소나 폼에는 싣지 않는다', async () => {
  const server = fakeServer(() => png());

  await embedImage(file(), { message: 7, apiKey: KEY, fetch: server.fetch });

  const [call] = server.calls;
  assert.ok(!call.url.includes(KEY));
  for (const [, value] of call.body.entries()) {
    assert.ok(typeof value !== 'string' || !value.includes(KEY));
  }
});

test('붙여 넣다 딸려 온 앞뒤 빈칸과 줄바꿈은 떼고 보낸다', async () => {
  const server = fakeServer(() => png());

  await embedImage(file(), { message: 0, apiKey: `  ${KEY}\r\n`, fetch: server.fetch });

  assert.deepEqual(server.calls[0].headers, { [KEY_HEADER]: KEY });
});

test('키 없이 열려 있는 서버에는 키 헤더를 붙이지 않는다', async () => {
  const server = fakeServer(() => png('0'));

  await embedImage(file(), { message: 0, fetch: server.fetch });

  assert.deepEqual(server.calls[0].headers, {});
});

test('서버가 숫자를 알려 주지 않으면 보낸 숫자를 쓴다', async () => {
  const response = { ...png(), headers: headersOf({}) };
  const server = fakeServer(() => response);

  const result = await embedImage(file(), { message: 42, apiKey: KEY, fetch: server.fetch });

  assert.equal(result.message, 42);
});

// --- 실패했을 때 ----------------------------------------------------------------

test('키가 틀리면 키 칸을 고치라고 알려 준다', async () => {
  const server = fakeServer(() => refused(401, { detail: 'X-API-Key 헤더에 올바른 API 키가 필요합니다' }));

  const error = await failureOf(embedImage(file(), { message: 1, apiKey: 'wrong', fetch: server.fetch }));

  assert.ok(error instanceof EmbedError);
  assert.ok(error instanceof CheckError); // 사용자에게 보여 줘도 되는 오류라는 표시
  assert.equal(error.field, 'key');
  assert.match(error.message, /API 키가 맞지 않습니다/);
  assert.ok(!error.message.includes('wrong')); // 넣은 키를 문구에 되풀이하지 않는다
});

test('키 없이 보냈는데 키가 필요한 서버였으면 키를 넣으라고 알려 준다', async () => {
  // 설정을 받지 못해 키 칸 없이 보냈을 때. 화면은 이 오류를 받고 키 칸을 보여 준다(embed.js).
  const server = fakeServer(() => refused(401, { detail: 'X-API-Key 헤더에 올바른 API 키가 필요합니다' }));

  const error = await failureOf(embedImage(file(), { message: 1, fetch: server.fetch }));

  assert.equal(error.field, 'key');
  assert.match(error.message, /API 키가 있어야/);
  assert.doesNotMatch(error.message, /맞지 않습니다/); // 넣은 키가 없으니 "틀렸다"고 하지 않는다
});

test('하루 상한을 다 썼으면 서버가 적어 보낸 안내를 그대로 보여 준다', async () => {
  const detail = '오늘 워터마크를 넣을 수 있는 횟수(모두 합쳐 하루 10번)를 다 썼습니다. 내일(UTC 기준) 다시 시도해 주세요';
  const server = fakeServer(() => refused(429, { detail }, { 'retry-after': '40000' }));

  const error = await failureOf(embedImage(file(), { message: 1, fetch: server.fetch }));

  assert.ok(error instanceof EmbedError);
  assert.equal(error.message, detail);
  assert.equal(error.field, null); // 어느 칸을 고쳐서 될 일이 아니다
});

test('호출 제한에 걸리면 서버가 알려 준 대기 시간을 그대로 보여 준다', async () => {
  const detail = '요청이 너무 많습니다. 42초 뒤에 다시 시도해 주세요';
  const server = fakeServer(() => refused(429, { detail }, { 'retry-after': '42' }));

  const error = await failureOf(embedImage(file(), { message: 1, apiKey: KEY, fetch: server.fetch }));

  assert.equal(error.message, detail);
});

test('이미지가 너무 작다는 서버의 설명을 그대로 보여 주고, 파일을 바꾸라고 알려 준다', async () => {
  const detail = '이미지가 너무 작습니다. 가로세로 128px 이상이어야 합니다';
  const server = fakeServer(() => refused(400, { detail }));

  const error = await failureOf(embedImage(file(), { message: 1, apiKey: KEY, fetch: server.fetch }));

  assert.equal(error.message, detail);
  assert.equal(error.field, 'file');
});

test('숫자가 범위를 벗어났다고 서버가 거절하면 숫자 칸을 가리킨다', async () => {
  const server = fakeServer(() => refused(422, { detail: [{ loc: ['body', 'message'], msg: 'too big' }] }));

  const error = await failureOf(embedImage(file(), { message: 70000, apiKey: KEY, fetch: server.fetch }));

  assert.equal(error.field, 'message');
  assert.match(error.message, /65535/);
});

test('서버 오류의 내용은 화면에 내보내지 않는다', async () => {
  const server = fakeServer(() => refused(500, { detail: 'Traceback: secret internals' }));

  const error = await failureOf(embedImage(file(), { message: 1, apiKey: KEY, fetch: server.fetch }));

  assert.match(error.message, /서버에 문제가 생겼습니다/);
  assert.ok(!error.message.includes('Traceback'));
});

test('본문이 JSON이 아닌 거절도 안내 문구로 바뀐다', async () => {
  const server = fakeServer(() => refused(413, undefined));

  const error = await failureOf(embedImage(file(), { message: 1, apiKey: KEY, fetch: server.fetch }));

  assert.ok(error instanceof EmbedError);
  assert.match(error.message, /다른 이미지로/);
});

test('서버에 닿지 못하면 연결을 확인하라고 알려 준다', async () => {
  const fetch = async () => { throw new TypeError('Failed to fetch'); };

  const error = await failureOf(embedImage(file(), { message: 1, apiKey: KEY, fetch }));

  assert.ok(error instanceof EmbedError);
  assert.match(error.message, /연결하지 못했습니다/);
});

test('빈 결과가 오면 성공으로 치지 않는다', async () => {
  const response = { ...png(), blob: async () => new Blob([]) };
  const server = fakeServer(() => response);

  const error = await failureOf(embedImage(file(), { message: 1, apiKey: KEY, fetch: server.fetch }));

  assert.match(error.message, /빈 결과/);
});

test('취소하면 오류 문구로 바꾸지 않고 그대로 멈춘다', async () => {
  const controller = new AbortController();
  const fetch = async (url, { signal }) => {
    controller.abort();
    throw signal.reason;
  };

  const error = await failureOf(embedImage(file(), { message: 1, apiKey: KEY, fetch, signal: controller.signal }));

  assert.ok(!(error instanceof EmbedError));
  assert.equal(error.name, 'AbortError');
});

// --- 보내기 전에 걸러 내기 -------------------------------------------------------

test('형식이 다르거나 너무 큰 파일은 올리기 전에 거르고, 넣기 화면의 말로 알려 준다', () => {
  assert.equal(embedFileProblem(file(), DEFAULT_CONFIG), null);

  const wrongType = embedFileProblem(file({ name: 'notes.pdf', type: 'application/pdf' }), DEFAULT_CONFIG);
  assert.match(wrongType, /PNG, JPEG, WebP/);
  assert.match(wrongType, /워터마크를 넣을 수 있습니다/);

  const tooBig = embedFileProblem(file({ size: 4097 }), { ...DEFAULT_CONFIG, max_upload_bytes: 4096 });
  assert.match(tooBig, /너무 큽니다/);
  assert.match(tooBig, /워터마크를 넣을 수 있습니다/);

  assert.match(embedFileProblem(file({ size: 0 }), DEFAULT_CONFIG), /빈 파일/);
});

test('숫자는 0부터 65535까지의 정수만 받는다', () => {
  assert.equal(MAX_MESSAGE, 65535);
  for (const good of ['0', '1234', '65535', ' 7 ', '007']) assert.equal(messageProblem(good), null, good);
  for (const bad of ['', '   ', '-1', '1.5', '65536', '1e3', '12a', '１２']) assert.ok(messageProblem(bad), bad);
  assert.equal(parseMessage(' 007 '), 7);
});

test('키가 필요한 서비스에서는 빈 키와 헤더에 실을 수 없는 글자를 보내기 전에 거른다', () => {
  assert.equal(keyProblem(KEY, 'key'), null);
  assert.equal(keyProblem(`${KEY}\n`, 'key'), null); // 앞뒤 줄바꿈은 떼고 본다
  assert.ok(keyProblem('', 'key'));
  assert.ok(keyProblem('   ', 'key'));
  assert.ok(keyProblem('키-한글', 'key'));
  assert.ok(keyProblem('two words', 'key'));
});

test('키를 받지 않는 서버에서는 키 칸을 따지지 않는다', () => {
  assert.equal(keyProblem('', 'open'), null);
  assert.equal(keyProblem('아무 글자', 'open'), null);
});

test('키 앞뒤의 빈칸만 떼고 내용은 바꾸지 않는다', () => {
  assert.equal(cleanKey(' \tabc-DEF_123\r\n'), 'abc-DEF_123');
  assert.equal(cleanKey(undefined), '');
});

test('서버가 알려 준 삽입 상태를 읽고, 모르는 값이면 키 없이 열려 있다고 본다', () => {
  assert.equal(embedMode({ embed: 'key' }), 'key');
  assert.equal(embedMode({ embed: 'open' }), 'open');
  assert.equal(embedMode({}), 'open'); // 설정을 받지 못했다. 키가 필요한 서버였다면 401을 받고 키 칸을 보여 준다(embed.js)
  assert.equal(embedMode({ embed: 'off' }), 'open'); // 예전에 있던 값
  assert.equal(embedMode({ embed: 'something-else' }), 'open');
  assert.equal(embedMode(undefined), 'open');
  assert.equal(embedMode(DEFAULT_CONFIG), 'open');
});

test('하루 상한이 있으면 몇 번까지인지 안내하고, 없으면 안내하지 않는다', () => {
  assert.match(dailyLimitNote({ embed_daily_limit: 10 }), /하루 10번/);
  assert.match(dailyLimitNote({ embed_daily_limit: 1 }), /하루 1번/);
  assert.equal(dailyLimitNote({ embed_daily_limit: 0 }), null); // 0은 상한 없음
  assert.equal(dailyLimitNote({}), null); // 옛 서버이거나 설정을 받지 못했다
  assert.equal(dailyLimitNote(undefined), null);
  for (const odd of [-1, 2.5, '10', null, Number.NaN]) {
    assert.equal(dailyLimitNote({ embed_daily_limit: odd }), null);
  }
});

test('내려받는 파일 이름은 원래 이름에 표시를 붙이고 확장자를 png로 바꾼다', () => {
  assert.equal(outputName('photo.jpg'), 'photo-watermarked.png');
  assert.equal(outputName('휴가 사진.final.webp'), '휴가 사진.final-watermarked.png');
  assert.equal(outputName('noext'), 'noext-watermarked.png');
  assert.equal(outputName('.png'), 'image-watermarked.png');
  assert.equal(outputName(''), 'image-watermarked.png');
});

// --- 키를 남기지 않는지 ----------------------------------------------------------

test('화면 코드는 키를 브라우저 저장소나 쿠키에 남기지 않는다', () => {
  for (const name of ['embed-logic.mjs', 'embed.js']) {
    const source = readFileSync(new URL(`../../app/static/${name}`, import.meta.url), 'utf8');
    for (const word of ['localStorage', 'sessionStorage', 'indexedDB', 'document.cookie']) {
      assert.ok(!source.includes(word), `${name}에 ${word}가 있다`);
    }
  }
});
