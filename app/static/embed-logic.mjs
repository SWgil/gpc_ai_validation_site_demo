// 워터마크 넣기 화면(/embed)의 "생각하는 부분". 화면 요소(DOM)를 만지지 않는다.
//
//   embedImage()      이미지와 숫자를 서버에 보내 워터마크가 든 PNG를 받는다
//   embedMode()       서버가 삽입을 어떻게 열어 두었는지 (키 없이 열림, 키 필요)
//   dailyLimitNote()  하루에 몇 번까지 넣을 수 있는지 알려 주는 문장
//   embedFileProblem() 올리기 전에 걸러 낼 수 있는 파일 문제를 찾는다
//   messageProblem()  함께 넣을 숫자가 받을 수 있는 값인지 본다
//   keyProblem()      API 키 칸을 보내기 전에 본다
//
// 확인 화면의 logic.mjs처럼 fetch를 바깥에서 받아서 브라우저 없이 node로 테스트한다(tests/js/embed.test.mjs).
// 화면에 붙이는 일은 embed.js가 한다.
//
// 서비스는 기본으로 키 없이 누구나 넣을 수 있게 열려 있다. 운영하는 사람이 삽입용 키를 설정한 서버에서만 키 칸을 쓴다.
// 그때 API 키는 사용자가 화면에 직접 넣는다. 이 파일을 포함해 서버가 내주는 어떤 파일에도 키는 없다.
// 받은 키는 삽입 요청의 헤더에만 싣고, 브라우저의 저장소나 쿠키, 주소에는 남기지 않는다(테스트가 확인한다).
import { CheckError, fileProblem } from './logic.mjs';

/** 함께 넣을 수 있는 가장 큰 숫자. 16비트다. 서버의 MAX_MESSAGE(app/watermark.py)와 같다. */
export const MAX_MESSAGE = 65535;

/** 서버가 삽입 요청에서 키를 읽는 헤더(app/main.py). */
export const KEY_HEADER = 'X-API-Key';

/**
 * 서버가 삽입을 어떻게 열어 두었는지. /v1/site-config의 embed 값이다.
 *   'open'  키 없이 누구나 넣을 수 있다 (서버의 기본값)
 *   'key'   API 키가 있어야 넣을 수 있다 (서버에 삽입용 키를 설정했을 때)
 * 값을 받지 못했거나 모르는 값이면 'open'으로 본다. 키가 필요한 서버였다면 요청이 401로 돌아오고,
 * 화면이 그때 키 칸을 보여 준다(embed.js). 반대로 'key'로 보면 열려 있는 서버에서 쓸데없이 키를 요구하게 된다.
 */
export function embedMode(config) {
  return config?.embed === 'key' ? 'key' : 'open';
}

/**
 * 하루에 몇 번까지 넣을 수 있는지 알려 주는 문장. /v1/site-config의 embed_daily_limit 값으로 만든다.
 * 상한이 없거나(0) 값을 받지 못했으면 null. 상한은 모든 방문자를 합쳐 세고, 날짜는 UTC로 바뀐다(app/main.py).
 */
export function dailyLimitNote(config) {
  const limit = config?.embed_daily_limit;
  if (!Number.isInteger(limit) || limit <= 0) return null;
  return `이 서비스는 모든 방문자를 합쳐 하루 ${limit}번까지 워터마크를 넣어 줍니다. 횟수는 UTC 기준 자정(한국 시간 오전 9시)에 새로 셉니다.`;
}

/** 사용자에게 그대로 보여 줘도 되는 오류. field는 어느 칸을 고쳐야 하는지다('file', 'message', 'key' 또는 null). */
export class EmbedError extends CheckError {
  constructor(message, field = null) {
    super(message);
    this.name = 'EmbedError';
    this.field = field;
  }
}

// --- 보내기 전에 걸러 내기 -------------------------------------------------------

/**
 * 올려 봐야 거절될 파일이면 그 이유를, 괜찮으면 null을 돌려준다.
 * 받는 형식과 용량은 확인 화면과 같아서 그쪽의 검사(logic.mjs)를 그대로 쓰고, 문구의 "확인"만 "넣기"로 바꾼다.
 */
export function embedFileProblem(file, config) {
  return fileProblem(file, config)?.replace('확인할 수 있습니다', '워터마크를 넣을 수 있습니다') ?? null;
}

/** 숫자 칸에 적힌 글자를 본다. 문제가 있으면 그 이유를, 괜찮으면 null을 돌려준다. 서버도 같은 검사를 한다. */
export function messageProblem(text) {
  const trimmed = String(text ?? '').trim();
  if (trimmed === '') return '함께 넣을 숫자를 적어 주세요. 정할 것이 없으면 0을 넣으면 됩니다.';
  if (!/^[0-9]+$/.test(trimmed)) return `숫자는 0부터 ${MAX_MESSAGE}까지의 정수만 넣을 수 있습니다.`;
  if (Number(trimmed) > MAX_MESSAGE) return `숫자가 너무 큽니다. 0부터 ${MAX_MESSAGE}까지 넣을 수 있습니다.`;
  return null;
}

/** 숫자 칸의 글자를 숫자로 바꾼다. messageProblem이 null일 때만 부른다. */
export function parseMessage(text) {
  return Number(String(text).trim());
}

/** 붙여 넣은 키의 앞뒤에 딸려 온 빈칸과 줄바꿈을 뗀다. */
export function cleanKey(text) {
  return String(text ?? '').trim();
}

/** API 키 칸을 본다. 문제가 있으면 그 이유를, 괜찮으면 null을 돌려준다. 키가 맞는지는 서버만 안다. */
export function keyProblem(text, mode) {
  const key = cleanKey(text);
  if (mode !== 'key') return null; // 키 없이 열려 있는 서버다. 칸 자체를 보여 주지 않는다
  if (key === '') return 'API 키를 넣어 주세요.';
  // 요청 헤더에는 영문, 숫자, 기호만 실을 수 있다. 다른 글자가 섞이면 브라우저가 요청을 보내지도 못한다.
  if (!/^[\x21-\x7e]+$/.test(key)) return 'API 키에 쓸 수 없는 글자(한글, 빈칸 등)가 섞여 있습니다. 다시 붙여 넣어 주세요.';
  return null;
}

/** 내려받을 파일의 이름. 결과는 항상 PNG라서 확장자를 바꾼다. photo.jpg → photo-watermarked.png */
export function outputName(name) {
  const base = String(name ?? '').replace(/\.[^./\\]*$/, '').trim();
  return `${base || 'image'}-watermarked.png`;
}

// --- 서버에 맡기기 --------------------------------------------------------------

/**
 * 이미지에 워터마크를 넣는다. { blob, message, name }을 돌려준다.
 *   blob     워터마크가 든 PNG
 *   message  서버가 넣었다고 알려 준 숫자
 *   name     내려받을 때 쓸 파일 이름
 *
 * apiKey가 빈 글자면 키 헤더를 붙이지 않는다(키 없이 열려 있는 서버용. 기본값이다).
 * 실패하면 EmbedError를 낸다. 취소(signal)는 그대로 다시 던진다.
 */
export async function embedImage(file, { message, apiKey = '', fetch, signal }) {
  const form = new FormData();
  form.append('image', file, file.name);
  form.append('message', String(message));

  const key = cleanKey(apiKey);
  const headers = key ? { [KEY_HEADER]: key } : {};

  let response;
  try {
    response = await fetch('/v1/embed', { method: 'POST', headers, body: form, signal });
  } catch (error) {
    if (isAbort(error, signal)) throw error;
    throw new EmbedError('서버에 연결하지 못했습니다. 인터넷 연결을 확인하고 다시 시도해 주세요.');
  }
  if (!response.ok) throw await failure(response, key !== '');

  let blob;
  try {
    blob = await response.blob();
  } catch (error) {
    if (isAbort(error, signal)) throw error;
    throw new EmbedError('결과 이미지를 받는 중에 연결이 끊겼습니다. 다시 시도해 주세요.');
  }
  if (blob.size === 0) throw new EmbedError('서버가 빈 결과를 돌려줬습니다. 잠시 뒤 다시 시도해 주세요.');

  const reported = response.headers.get('x-watermark-message');
  return {
    blob,
    message: reported !== null && /^[0-9]+$/.test(reported) ? Number(reported) : Number(message),
    name: outputName(file.name),
  };
}

/** 실패한 응답을 사용자에게 보여 줄 문구로 바꾼다. sentKey는 요청에 키를 실어 보냈는지다. */
async function failure(response, sentKey) {
  let body = null;
  try {
    body = await response.json();
  } catch {
    // 본문이 JSON이 아니다. 아래에서 상태 코드만으로 안내한다.
  }
  const detail = typeof body?.detail === 'string' ? body.detail : null;

  switch (response.status) {
    case 401:
      if (!sentKey) return new EmbedError('이 서비스는 API 키가 있어야 워터마크를 넣을 수 있습니다. 키를 넣어 주세요.', 'key');
      return new EmbedError('API 키가 맞지 않습니다. 키를 다시 확인해 주세요.', 'key');
    case 429:
      // 분당 제한("N초 뒤에 다시 시도해 주세요")이나 하루 상한("오늘 ... 다 썼습니다")에 걸렸다.
      // 어느 쪽이든 서버가 적어 보낸 문장을 그대로 쓴다(app/main.py).
      return new EmbedError(detail ?? '요청이 너무 많습니다. 잠시 뒤 다시 시도해 주세요.');
    case 422:
      // 숫자가 범위를 벗어났을 때. 화면이 먼저 거르므로 보통은 여기까지 오지 않는다.
      return new EmbedError(`함께 넣을 숫자를 확인해 주세요. 0부터 ${MAX_MESSAGE}까지의 정수여야 합니다.`, 'message');
    default:
      if (response.status >= 500) return new EmbedError('서버에 문제가 생겼습니다. 잠시 뒤 다시 시도해 주세요.');
      // 400, 413: 이미지가 너무 작거나 크거나 읽을 수 없을 때. 서버가 이유를 문장으로 적어 보낸다(app/images.py).
      return new EmbedError(detail ?? '요청을 처리할 수 없습니다. 다른 이미지로 다시 시도해 주세요.', detail ? 'file' : null);
  }
}

function isAbort(error, signal) {
  return signal?.aborted === true || error?.name === 'AbortError';
}
