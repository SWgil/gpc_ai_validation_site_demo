// 화면의 "생각하는 부분". 화면 요소(DOM)를 만지지 않는다.
//
//   checkImage()      서버와 주고받으며 검사를 끝까지 진행한다
//   describeResult()  서버가 준 숫자를 사람이 읽는 말로 바꾼다
//   fileProblem()     올리기 전에 걸러 낼 수 있는 문제를 찾는다
//
// fetch와 시계를 바깥에서 받기 때문에 브라우저 없이 node에서 테스트할 수 있다(tests/js/).
// 화면에 붙이는 일은 app.js가 한다.

/** 서버에서 설정을 받지 못했을 때 쓰는 값. 서버의 기본값(app/config.py)과 같다. */
export const DEFAULT_CONFIG = Object.freeze({
  upload_flow: false,
  max_upload_bytes: 10 * 1024 * 1024,
  max_pixels: 2048 * 2048,
  min_side: 128,
  content_types: Object.freeze(['image/png', 'image/jpeg', 'image/webp']),
  job_retention_days: 7,
});

const POLL_FIRST_DELAY_MS = 500;
const POLL_MAX_DELAY_MS = 3000;
const POLL_GIVE_UP_MS = 60_000;

/** 사용자에게 그대로 보여 줘도 되는 오류. message가 곧 화면에 나가는 문구다. */
export class CheckError extends Error {
  constructor(message) {
    super(message);
    this.name = 'CheckError';
  }
}

// --- 검사 진행 -----------------------------------------------------------------

/**
 * 이미지 한 장을 검사한다. { result, route }를 돌려준다.
 *
 * route는 어느 길로 검사했는지다.
 *   'bucket'  업로드 주소를 받아 버킷에 직접 올리고, 결과가 적힐 때까지 조회한다 (README 8장의 흐름)
 *   'direct'  파일을 요청에 실어 서버로 보내고 그 자리에서 결과를 받는다 (/v1/detect)
 *
 * 업로드 흐름이 켜져 있으면 'bucket'으로 간다. 다만 버킷으로 가는 요청이 브라우저에서 막히면
 * (버킷에 CORS 설정이 없을 때 그렇다) 'direct'로 바꿔 검사를 끝낸다. 화면이 멈추는 것보다 낫다.
 *
 * onStage에는 지금 하는 일이 'request-url' → 'upload' → 'wait' 또는 'direct'로 전달된다.
 */
export async function checkImage(file, { config, fetch, sleep, now, signal, onStage = () => {} }) {
  if (config.upload_flow) {
    onStage('request-url');
    const started = await callApi(fetch, '/v1/uploads', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content_type: file.type }),
      signal,
    });

    onStage('upload');
    const uploaded = await putToBucket(fetch, started.upload, file, signal);
    if (uploaded) {
      onStage('wait');
      const result = await waitForResult(started.job_id, { fetch, sleep, now, signal });
      return { result, route: 'bucket' };
    }
  }

  onStage('direct');
  const form = new FormData();
  form.append('image', file, file.name);
  const result = await callApi(fetch, '/v1/detect', { method: 'POST', body: form, signal });
  return { result, route: 'direct' };
}

/** 받은 주소로 파일을 올린다. 올렸으면 true, 브라우저가 요청 자체를 막았으면 false. */
async function putToBucket(fetch, upload, file, signal) {
  let response;
  try {
    // 받은 헤더를 그대로 붙인다. 헤더가 하나라도 다르면 서명이 맞지 않아 버킷이 거절한다.
    response = await fetch(upload.url, { method: upload.method, headers: upload.headers, body: file, signal });
  } catch (error) {
    if (isAbort(error, signal)) throw error;
    // 응답을 받지도 못했다. 다른 주소(버킷)로 가는 요청이라, 버킷이 "이 사이트에서 온 요청을 받겠다"(CORS)고
    // 해 두지 않으면 브라우저가 보내기 전에 막는다. 네트워크가 끊겨도 여기로 온다.
    return false;
  }
  if (response.ok) return true;
  if (response.status === 400) throw new CheckError('파일이 너무 큽니다. 더 작은 이미지로 다시 시도해 주세요.');
  if (response.status === 403) throw new CheckError('업로드 주소가 만료됐습니다. 다시 시도해 주세요.');
  throw new CheckError(`파일을 올리지 못했습니다(상태 코드 ${response.status}). 잠시 뒤 다시 시도해 주세요.`);
}

/** 작업이 done이나 failed가 될 때까지 조회한다. 간격을 조금씩 늘리고, 60초가 지나면 그만둔다. */
async function waitForResult(jobId, { fetch, sleep, now, signal }) {
  const startedAt = now();
  let delay = POLL_FIRST_DELAY_MS;
  while (now() - startedAt < POLL_GIVE_UP_MS) {
    await sleep(delay, signal);
    delay = Math.min(Math.round(delay * 1.5), POLL_MAX_DELAY_MS);

    const response = await request(fetch, `/v1/jobs/${jobId}`, { signal });
    if (response.status === 429) {
      // 조회가 호출 제한에 걸렸다. 서버가 알려 준 만큼 쉬고 이어서 기다린다.
      await sleep(retryAfterMs(response), signal);
      continue;
    }
    const job = await readBody(response);
    if (job.status === 'done') return job.result;
    if (job.status === 'failed') throw new CheckError(job.error || '올린 파일을 처리할 수 없습니다.');
  }
  throw new CheckError('검사가 예상보다 오래 걸리고 있습니다. 잠시 뒤 다시 시도해 주세요.');
}

function retryAfterMs(response) {
  const seconds = Number(response.headers.get('retry-after'));
  return Number.isFinite(seconds) && seconds > 0 ? Math.min(seconds, 30) * 1000 : POLL_MAX_DELAY_MS;
}

/** 화면이 쓸 한도를 서버에서 받는다. 받지 못해도 화면은 기본값으로 돈다. */
export async function loadConfig(fetch) {
  try {
    const response = await fetch('/v1/site-config');
    if (!response.ok) return DEFAULT_CONFIG;
    return { ...DEFAULT_CONFIG, ...(await response.json()) };
  } catch {
    return DEFAULT_CONFIG;
  }
}

async function callApi(fetch, url, options) {
  return readBody(await request(fetch, url, options));
}

async function request(fetch, url, options) {
  try {
    return await fetch(url, options);
  } catch (error) {
    if (isAbort(error, options.signal)) throw error;
    throw new CheckError('서버에 연결하지 못했습니다. 인터넷 연결을 확인하고 다시 시도해 주세요.');
  }
}

/** 성공이면 본문(JSON)을, 실패면 사용자에게 보여 줄 문구를 담은 CheckError를 낸다. */
async function readBody(response) {
  let body = null;
  try {
    body = await response.json();
  } catch {
    // 본문이 JSON이 아니다. 아래에서 상태 코드만으로 안내한다.
  }
  if (response.ok && body !== null) return body;
  if (response.status >= 500 || response.ok) {
    throw new CheckError('서버에 문제가 생겼습니다. 잠시 뒤 다시 시도해 주세요.');
  }
  // 400, 404, 413, 429: 서버가 이유를 사람이 읽는 문장으로 적어 보낸다(app/main.py, app/images.py).
  if (typeof body?.detail === 'string') throw new CheckError(body.detail);
  throw new CheckError('요청을 처리할 수 없습니다. 다른 이미지로 다시 시도해 주세요.');
}

function isAbort(error, signal) {
  return signal?.aborted === true || error?.name === 'AbortError';
}

// --- 올리기 전에 걸러 내기 -------------------------------------------------------

/** 올려 봐야 거절될 파일이면 그 이유를, 괜찮으면 null을 돌려준다. 서버도 같은 검사를 다시 한다. */
export function fileProblem(file, config) {
  if (!config.content_types.includes(file.type)) {
    return 'PNG, JPEG, WebP 이미지만 확인할 수 있습니다.';
  }
  if (file.size === 0) return '빈 파일입니다. 다른 이미지를 골라 주세요.';
  if (file.size > config.max_upload_bytes) {
    return `파일이 너무 큽니다(${formatBytes(file.size)}). 최대 ${formatBytes(config.max_upload_bytes)}까지 확인할 수 있습니다.`;
  }
  return null;
}

// --- 결과를 사람이 읽는 말로 -----------------------------------------------------

const ROUTES = {
  bucket: '저장소에 올린 뒤 따로 검사 (업로드 흐름)',
  direct: '서버로 직접 보내 검사',
  example: '예시 (실제로 검사하지 않음)',
};

/**
 * 서버의 검출 결과(/v1/detect 응답, 또는 작업의 result)를 화면에 그릴 내용으로 바꾼다.
 * rows는 "자세히 보기"에 들어가는 줄이다. { label, value, hint? }
 */
export function describeResult(result, route) {
  const { matched_bits: matched, total_bits: total } = result;
  const required = requiredMatches(total, result.threshold);
  const percent = Math.round((matched / total) * 100);

  const rows = [
    { label: '일치한 서명 비트', value: `${matched} / ${total} (${percent}%)` },
    { label: '검출 기준', value: `${total}비트 중 ${required}비트 이상` },
    {
      label: '우연히 이만큼 맞을 확률',
      value: formatProbability(result.p_value),
      hint: `이 값이 ${formatProbability(result.threshold)}보다 작아야 검출로 봅니다.`,
    },
  ];
  if (result.detected && result.message !== null) {
    const row = { label: '담긴 숫자', value: String(result.message) };
    if (matched < total) row.hint = '서명이 일부만 맞았습니다. 이 숫자도 일부 비트가 틀렸을 수 있습니다.';
    rows.push(row);
  }
  rows.push(
    { label: '이미지 크기', value: `${result.image.width} × ${result.image.height}` },
    { label: '검출 방식', value: result.method },
    { label: '처리 경로', value: ROUTES[route] ?? route },
  );

  if (result.detected) {
    return {
      tone: 'found',
      title: '워터마크가 검출되었습니다',
      summary: `이 이미지에서 이 서비스가 넣은 워터마크를 찾았습니다. 서명 ${total}비트 가운데 ${matched}비트가 일치합니다.`,
      matched, total, required, rows,
    };
  }
  return {
    tone: 'none',
    title: '워터마크를 찾지 못했습니다',
    summary:
      '이 이미지에서는 이 서비스의 워터마크가 확인되지 않았습니다. '
      + '워터마크가 없는 이미지이거나, 크기를 바꾸거나 자르거나 돌리는 과정에서 읽지 못하게 됐을 수 있습니다.',
    matched, total, required, rows,
  };
}

/** 공정한 동전을 n번 던져 앞면이 k번 이상 나올 확률. 서버의 binomial_tail(app/watermark.py)과 같은 계산이다. */
export function binomialTail(k, n) {
  let ways = 0;
  let term = 1; // C(n, 0)
  for (let i = 0; i <= n; i += 1) {
    if (i >= k) ways += term;
    term = (term * (n - i)) / (i + 1); // C(n, i) → C(n, i + 1)
  }
  return ways / 2 ** n;
}

/** 검출로 보려면 n비트 중 몇 비트가 맞아야 하는지. 우연히 그만큼 맞을 확률이 threshold보다 작아지는 첫 개수다. */
export function requiredMatches(n, threshold) {
  for (let k = 0; k <= n; k += 1) {
    if (binomialTail(k, n) < threshold) return k;
  }
  return n + 1; // 다 맞아도 기준을 넘지 못한다
}

const SUPERSCRIPT = { '-': '⁻', 0: '⁰', 1: '¹', 2: '²', 3: '³', 4: '⁴', 5: '⁵', 6: '⁶', 7: '⁷', 8: '⁸', 9: '⁹' };

/** 확률을 적는다. 크면 퍼센트(44%), 아주 작으면 10의 거듭제곱(3.6 × 10⁻¹⁵). */
export function formatProbability(p) {
  if (p === 0) return '0';
  if (p >= 0.0001) {
    const percent = p * 100;
    return `${percent >= 1 ? Math.round(percent) : Number(percent.toPrecision(2))}%`;
  }
  const [mantissa, exponent] = p.toExponential(1).split('e');
  const power = [...String(Number(exponent))].map((char) => SUPERSCRIPT[char]).join('');
  return `${Number(mantissa)} × 10${power}`;
}

export function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes}B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)}KB`;
  return `${Number((bytes / (1024 * 1024)).toFixed(1))}MB`;
}

const TYPE_LABELS = { 'image/png': 'PNG', 'image/jpeg': 'JPEG', 'image/webp': 'WebP' };

export function typeLabel(mime) {
  return TYPE_LABELS[mime] ?? '알 수 없는 형식';
}

// --- 예시 결과 -----------------------------------------------------------------

const METHOD = 'blind-watermark 0.4.4 (DWT-DCT-SVD)';

/** "결과 화면 미리 보기"에 쓰는 꾸민 결과. 서버를 부르지 않는다. 모양은 실제 결과와 같다. */
export const EXAMPLES = Object.freeze({
  found: {
    file: { name: '예시-워터마크-있음.png', type: 'image/png', size: 1_258_291 },
    result: {
      detected: true, message: 1234, matched_bits: 48, total_bits: 48, bit_accuracy: 1,
      p_value: binomialTail(48, 48), threshold: 1e-6, method: METHOD, image: { width: 1024, height: 768 },
    },
  },
  none: {
    file: { name: '예시-워터마크-없음.jpg', type: 'image/jpeg', size: 372_736 },
    result: {
      detected: false, message: null, matched_bits: 26, total_bits: 48, bit_accuracy: 0.5417,
      p_value: binomialTail(26, 48), threshold: 1e-6, method: METHOD, image: { width: 1280, height: 853 },
    },
  },
});
