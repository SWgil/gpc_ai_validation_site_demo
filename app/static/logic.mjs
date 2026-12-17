// 화면의 "생각하는 부분". 화면 요소(DOM)를 만지지 않는다.
//
//   checkImage()      서버와 주고받으며 검사를 끝까지 진행한다
//   describeResult()  서버가 준 숫자를 사람이 읽는 말로 바꾼다
//   describeC2pa()    서버가 준 C2PA 검증 결과를 사람이 읽는 말로 바꾼다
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

// --- C2PA 검증 결과를 사람이 읽는 말로 ---------------------------------------------

const C2PA_LISTS = {
  c2pa: 'C2PA 공식 신뢰 목록',
  interim: '임시 신뢰 목록 (공식 목록 이전에 쓰이던 목록. 2026년 1월에 동결됨)',
};

/** 출처 유형(IPTC Digital Source Type)의 뜻. 표에 없는 값은 적힌 그대로 보여 준다. */
const C2PA_SOURCE_TYPES = {
  trainedAlgorithmicMedia: 'AI가 생성',
  compositeWithTrainedAlgorithmicMedia: 'AI가 생성한 요소가 섞임',
  algorithmicMedia: '알고리즘으로 생성 (학습한 모델이 아님)',
  digitalCapture: '카메라로 촬영',
  computationalCapture: '카메라로 촬영한 뒤 기기가 계산으로 합성',
  compositeCapture: '촬영한 것 여러 장을 합성',
  compositeSynthetic: '합성 요소가 섞임',
  digitalCreation: '사람이 디지털 도구로 제작',
  humanEdits: '사람이 편집',
  minorHumanEdits: '사람이 조금 손봄',
  screenCapture: '화면 캡처',
  negativeFilm: '필름을 스캔',
  positiveFilm: '필름을 스캔',
  print: '인쇄물을 스캔',
};

/** 작업 기록에 자주 나오는 값의 뜻. */
const C2PA_ACTIONS = {
  'c2pa.created': '새로 만듦',
  'c2pa.opened': '기존 파일을 엶',
  'c2pa.edited': '편집',
  'c2pa.converted': '형식 변환',
  'c2pa.cropped': '자르기',
  'c2pa.resized': '크기 변경',
  'c2pa.color_adjustments': '색 보정',
  'c2pa.filtered': '필터 적용',
  'c2pa.drawing': '그리기',
  'c2pa.placed': '다른 이미지를 넣음',
  'c2pa.published': '게시',
  'c2pa.transcoded': '다시 인코딩',
  'c2pa.watermarked': '워터마크 삽입',
};

/** 검증 실패 코드의 뜻. 표에 없는 코드는 코드와 라이브러리의 설명을 그대로 보여 준다. */
const C2PA_ISSUES = {
  'assertion.dataHash.mismatch': '서명한 뒤에 이미지 내용이 바뀌었습니다.',
  'assertion.hashedURI.mismatch': '서명한 뒤에 기록의 일부가 바뀌었습니다.',
  'assertion.missing': '서명에 적힌 기록 가운데 빠진 것이 있습니다.',
  'claimSignature.mismatch': '서명이 기록과 맞지 않습니다.',
  'claimSignature.missing': '서명이 없습니다.',
  'signingCredential.expired': '서명에 쓴 인증서가 서명한 시점에 유효 기간 밖이었습니다.',
  'signingCredential.invalid': '서명에 쓴 인증서가 C2PA 서명에 쓸 수 있는 조건을 갖추지 못했습니다.',
  'signingCredential.revoked': '서명에 쓴 인증서가 폐기됐습니다.',
  'timeStamp.mismatch': '서명 시각을 증명하는 타임스탬프가 서명과 맞지 않습니다.',
  'timeStamp.outsideValidity': '타임스탬프의 시각이 인증서의 유효 기간 밖입니다.',
  'algorithm.unsupported': '검증기가 지원하지 않는 방식으로 서명됐습니다.',
  'manifest.unreadable': '자격 증명이 깨져 있어 읽을 수 없습니다.',
};

/**
 * 서버의 C2PA 검증 결과(검출 결과의 c2pa)를 화면에 그릴 내용으로 바꾼다.
 * 결과에 c2pa가 없으면(검증이 꺼진 서버, 또는 이 기능이 생기기 전에 저장된 결과) null을 돌려준다.
 *
 * 여기 나오는 이름과 도구는 파일을 만든 쪽이 적어 넣은 글자다. 화면에는 textContent로만 넣는다.
 */
export function describeC2pa(c2pa) {
  if (!c2pa || typeof c2pa.status !== 'string') return null;
  const method = c2pa.method ? [{ label: '검증 방식', value: c2pa.method }] : [];

  if (c2pa.status === 'none') {
    return {
      tone: 'none',
      label: '정보 없음',
      title: 'C2PA 정보가 없습니다',
      summary:
        '이 파일에는 콘텐츠 자격 증명이 붙어 있지 않습니다. 처음부터 없었을 수도 있고, 메신저나 SNS를 거치거나 다시 저장하면서 지워졌을 수도 있습니다. '
        + '정보가 없다는 것만으로 AI가 만들지 않았다고 볼 수는 없습니다.',
      rows: method,
    };
  }
  if (!['trusted', 'valid', 'invalid'].includes(c2pa.status)) {
    const remote = c2pa.reason === 'remote_manifest';
    return {
      tone: 'unavailable',
      label: '확인 못 함',
      title: remote ? 'C2PA 정보가 파일 밖에 있습니다' : 'C2PA 정보를 확인하지 못했습니다',
      summary: remote
        ? '이 파일에는 자격 증명이 다른 주소에 있다고만 적혀 있습니다. 이 서비스는 안전을 위해 파일이 가리키는 주소로 받으러 가지 않으므로 확인하지 못했습니다.'
        : '자격 증명을 읽는 중에 문제가 생겼습니다. 워터마크 결과에는 영향이 없습니다.',
      rows: method,
    };
  }

  const signer = c2pa.signer ?? {};
  const who = signer.issuer || signer.common_name || '이름이 적히지 않은 서명자';
  const sources = (c2pa.digital_source_types ?? []).map((kind) => C2PA_SOURCE_TYPES[kind] ?? kind);
  const issues = (c2pa.issues ?? []).map(
    (issue) => C2PA_ISSUES[issue.code] ?? [issue.code, issue.explanation].filter(Boolean).join(': '),
  );

  const rows = [];
  if (issues.length > 0) rows.push({ label: '검증에서 걸린 것', value: issues.join(' ') });
  if (!c2pa.signer) {
    // 기록이 깨져서 서명자조차 읽지 못한 경우다. 걸린 것과 검증 방식만 보여 준다.
    return {
      tone: 'invalid',
      label: '검증 실패',
      title: 'C2PA 검증에 실패했습니다',
      summary: `${issues[0] ?? '자격 증명이 올바르지 않습니다.'} 이 파일에 적힌 출처 정보는 믿을 수 없습니다.`,
      rows: [...rows, ...method],
    };
  }
  rows.push({
    label: '서명자',
    value: [signer.issuer, signer.common_name].filter(Boolean).join(' · ') || '적혀 있지 않음',
    hint: '서명에 쓴 인증서에 적힌 이름입니다.',
  });
  if (c2pa.status === 'trusted') {
    rows.push({ label: '신뢰 목록', value: C2PA_LISTS[c2pa.trust_list] ?? '신뢰 목록에 있음' });
  } else if (c2pa.status === 'valid') {
    rows.push({ label: '신뢰 목록', value: '목록에 없음', hint: 'C2PA 공식 목록과 임시 목록 어디에도 이 서명자의 발급자가 없습니다.' });
  }
  rows.push({
    label: '서명 시각',
    value: signer.signed_at ? formatTime(signer.signed_at) : '타임스탬프 없음',
    hint: signer.signed_at ? '타임스탬프 기관이 증명한 시각입니다.' : '서명 시각을 증명하는 타임스탬프가 함께 들어 있지 않습니다.',
  });
  if (c2pa.claim_generator) rows.push({ label: '기록을 만든 도구', value: c2pa.claim_generator });
  if (sources.length > 0) rows.push({ label: '출처 유형', value: sources.join(', ') });
  if ((c2pa.actions ?? []).length > 0) {
    rows.push({ label: '작업 기록', value: c2pa.actions.map((action) => C2PA_ACTIONS[action] ?? action).join(', ') });
  }
  if (c2pa.ingredient_count > 0) {
    rows.push({ label: '재료로 쓴 파일', value: `${c2pa.ingredient_count}개`, hint: '이 이미지를 만들 때 가져다 쓴 다른 파일의 수입니다.' });
  }
  if (signer.algorithm) rows.push({ label: '서명 방식', value: signer.algorithm });
  rows.push(...method);

  const claims = c2pa.ai_generated ? ' 기록에는 AI가 만든 이미지라고 적혀 있습니다.' : '';
  if (c2pa.status === 'trusted') {
    return {
      tone: 'trusted',
      label: '확인됨',
      title: 'C2PA 서명이 확인되었습니다',
      summary:
        `${who}의 인증서로 서명됐고, 서명한 뒤에 이미지가 바뀌지 않았습니다. 이 서명자는 신뢰 목록에 있습니다.${claims} `
        + '기록의 내용은 서명자가 적은 것이고, 이 서비스가 사실인지 확인한 것은 아닙니다.',
      rows,
    };
  }
  if (c2pa.status === 'valid') {
    return {
      tone: 'valid',
      label: '서명자 미확인',
      title: '서명은 맞지만 서명자를 확인할 수 없습니다',
      summary:
        `서명과 이미지는 서로 맞습니다. 다만 서명에 쓴 인증서(${who})가 신뢰 목록에 없습니다. `
        + `인증서는 누구나 만들어 서명할 수 있으므로, 적힌 내용을 누가 보증하는지 알 수 없습니다.${claims}`,
      rows,
    };
  }
  return {
    tone: 'invalid',
    label: '검증 실패',
    title: 'C2PA 검증에 실패했습니다',
    summary: `${issues[0] ?? '자격 증명이 올바르지 않습니다.'} 이 파일에 적힌 출처 정보는 믿을 수 없습니다.`,
    rows,
  };
}

/** ISO 형식의 시각을 "2026-12-17 07:30 (UTC)"로 적는다. 읽을 수 없으면 받은 그대로 돌려준다. */
export function formatTime(iso) {
  const time = new Date(iso);
  if (Number.isNaN(time.getTime())) return String(iso);
  return `${time.toISOString().slice(0, 16).replace('T', ' ')} (UTC)`;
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
const C2PA_METHOD = 'c2pa-python 0.39.1';

/** "결과 화면 미리 보기"에 쓰는 꾸민 결과. 서버를 부르지 않는다. 모양은 실제 결과와 같다. */
export const EXAMPLES = Object.freeze({
  found: {
    file: { name: '예시-워터마크-있음.png', type: 'image/png', size: 1_258_291 },
    result: {
      detected: true, message: 1234, matched_bits: 48, total_bits: 48, bit_accuracy: 1,
      p_value: binomialTail(48, 48), threshold: 1e-6, method: METHOD, image: { width: 1024, height: 768 },
      c2pa: { status: 'none', method: C2PA_METHOD },
    },
  },
  none: {
    file: { name: '예시-워터마크-없음.jpg', type: 'image/jpeg', size: 372_736 },
    result: {
      detected: false, message: null, matched_bits: 26, total_bits: 48, bit_accuracy: 0.5417,
      p_value: binomialTail(26, 48), threshold: 1e-6, method: METHOD, image: { width: 1280, height: 853 },
      // 워터마크는 없지만 C2PA 기록은 붙어 있는 경우. 서명자와 도구 이름은 지어낸 것이다.
      c2pa: {
        status: 'trusted', trust_list: 'c2pa',
        signer: { issuer: '예시 이미지 회사', common_name: '예시 생성 도구 서명 인증서', algorithm: 'Es256', signed_at: '2026-12-01T03:20:00+00:00' },
        claim_generator: '예시 생성 도구 1.0', title: null,
        actions: ['c2pa.created'], digital_source_types: ['trainedAlgorithmicMedia'], ai_generated: true,
        ingredient_count: 0, manifest_count: 1, issues: [], method: C2PA_METHOD,
      },
    },
  },
});
