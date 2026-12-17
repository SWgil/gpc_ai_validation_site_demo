// 화면에 붙이는 부분. 누르고 끌어다 놓는 일을 받아 logic.mjs에 넘기고, 돌아온 내용을 화면에 그린다.
//
// 화면은 네 가지 모습 가운데 하나만 보인다.
//   pick      파일 고르기
//   checking  확인 중
//   result    결과
//   error     확인하지 못함
//
// 서버나 파일에서 온 글자는 모두 textContent로만 넣는다. HTML로 해석될 일이 없다.
import {
  CheckError,
  DEFAULT_CONFIG,
  EXAMPLES,
  checkImage,
  describeC2pa,
  describeResult,
  fileProblem,
  formatBytes,
  loadConfig,
  typeLabel,
} from './logic.mjs';

const $ = (id) => document.getElementById(id);
const VIEWS = ['pick', 'checking', 'result', 'error'];

const STAGE_TEXT = {
  'request-url': '올릴 주소를 받는 중입니다',
  upload: '이미지를 올리는 중입니다',
  wait: '워터마크와 자격 증명을 확인하는 중입니다',
  direct: '이미지를 보내 워터마크와 자격 증명을 확인하는 중입니다',
};

let config = DEFAULT_CONFIG;
let currentFile = null; // "다시 시도"에 쓴다
let controller = null; // "취소"에 쓴다
let previewUrl = null;

// --- 화면 바꾸기 ----------------------------------------------------------------

function show(view) {
  for (const name of VIEWS) $(`view-${name}`).hidden = name !== view;
}

function backToPick() {
  controller?.abort();
  controller = null;
  currentFile = null;
  clearPreview();
  $('pick-error').hidden = true;
  show('pick');
  $('pick-button').focus();
}

function setPreview(file) {
  clearPreview();
  previewUrl = URL.createObjectURL(file); // 브라우저 안에서만 통하는 주소. 파일이 밖으로 나가지 않는다
  for (const id of ['checking-thumb', 'result-thumb']) {
    $(id).src = previewUrl;
    $(id).hidden = false;
  }
}

function clearPreview() {
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = null;
  for (const id of ['checking-thumb', 'result-thumb']) {
    $(id).removeAttribute('src');
    $(id).hidden = true;
  }
}

function fileLine(file, image) {
  const parts = [typeLabel(file.type), formatBytes(file.size)];
  if (image) parts.push(`${image.width} × ${image.height}`);
  return parts.join(' · ');
}

// --- 검사 ----------------------------------------------------------------------

/** 고른 파일을 받는다. 올려 봐야 거절될 파일이면 고르는 화면에서 바로 알려 준다. */
function accept(file) {
  const problem = fileProblem(file, config);
  if (problem) {
    $('pick-error').textContent = problem;
    $('pick-error').hidden = false;
    return;
  }
  $('pick-error').hidden = true;
  currentFile = file;
  setPreview(file);
  check(file);
}

async function check(file) {
  controller = new AbortController();
  const { signal } = controller;

  $('checking-name').textContent = file.name;
  $('checking-meta').textContent = fileLine(file);
  showStage(config.upload_flow ? 'request-url' : 'direct');
  show('checking');

  try {
    const { result, route } = await checkImage(file, {
      config,
      fetch: (url, options) => fetch(url, options),
      sleep,
      now: () => performance.now(),
      signal,
      onStage: showStage,
    });
    if (signal.aborted) return;
    showResult(result, route, file);
  } catch (error) {
    if (signal.aborted) return; // 취소했다. 화면은 이미 고르는 화면으로 돌아가 있다
    showError(error);
  }
}

function showStage(stage) {
  $('checking-stage').textContent = STAGE_TEXT[stage] ?? '확인하는 중입니다';

  // 세 단계 표시는 업로드 흐름으로 갈 때만 뜻이 있다. 서버로 직접 보낼 때는 한 번에 끝난다.
  const steps = [...$('checking-steps').children];
  const current = steps.findIndex((step) => step.dataset.step === stage);
  $('checking-steps').hidden = current === -1;
  steps.forEach((step, index) => {
    step.dataset.state = index < current ? 'done' : index === current ? 'current' : 'todo';
  });
}

function sleep(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason);
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      reject(signal.reason);
    }
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

// --- 결과 그리기 ----------------------------------------------------------------

function showResult(result, route, file) {
  const view = describeResult(result, route);

  $('example-badge').hidden = route !== 'example';
  $('verdict').dataset.tone = view.tone;
  $('result-title').textContent = view.title;
  $('result-summary').textContent = view.summary;
  $('result-name').textContent = file.name;
  $('result-meta').textContent = fileLine(file, result.image);

  // 막대의 길이와 기준선 위치. 스타일 속성을 글자로 쓰지 않고 값만 바꾼다(보안 정책이 인라인 스타일을 막는다).
  $('meter-count').textContent = `${view.matched} / ${view.total}`;
  $('meter-fill').style.width = `${(view.matched / view.total) * 100}%`;
  $('meter-tick').style.left = `${(view.required / view.total) * 100}%`;
  $('meter').dataset.tone = view.tone;
  $('meter').setAttribute('aria-label', `서명 ${view.total}비트 중 ${view.matched}비트 일치. 검출 기준은 ${view.required}비트 이상`);
  $('meter-caption').textContent =
    `세로선이 검출 기준(${view.required}비트)입니다. 워터마크가 없는 이미지는 보통 절반(${view.total / 2}비트) 안팎이 맞습니다.`;

  fillRows($('result-rows'), view.rows);
  showC2pa(result.c2pa);

  show('result');
  $('result-title').focus();
}

/** 워터마크 결과 아래에 C2PA 검증 결과를 그린다. 결과에 그 정보가 없으면 칸을 통째로 숨긴다. */
function showC2pa(c2pa) {
  const view = describeC2pa(c2pa);
  $('c2pa').hidden = view === null;
  if (view === null) return;

  $('c2pa').dataset.tone = view.tone;
  $('c2pa-label').textContent = view.label;
  $('c2pa-title').textContent = view.title;
  $('c2pa-summary').textContent = view.summary;
  $('c2pa-details').open = false;
  $('c2pa-details').hidden = view.rows.length === 0;
  fillRows($('c2pa-rows'), view.rows);
}

/** "자세히 보기"의 줄을 채운다. 값은 파일이나 서버에서 온 글자일 수 있으므로 textContent로만 넣는다. */
function fillRows(list, rows) {
  list.replaceChildren();
  for (const row of rows) {
    const term = document.createElement('dt');
    term.textContent = row.label;
    const value = document.createElement('dd');
    value.textContent = row.value;
    if (row.hint) {
      const hint = document.createElement('small');
      hint.textContent = row.hint;
      value.append(hint);
    }
    list.append(term, value);
  }
}

function showError(error) {
  // CheckError의 문구는 사용자에게 보여 주려고 쓴 것이다. 그 밖의 오류는 내용을 화면에 내보내지 않는다.
  $('error-message').textContent =
    error instanceof CheckError ? error.message : '알 수 없는 문제가 생겼습니다. 잠시 뒤 다시 시도해 주세요.';
  if (!(error instanceof CheckError)) console.error(error);
  show('error');
  $('error-title').focus();
}

function showExample(key) {
  const example = EXAMPLES[key];
  clearPreview(); // 예시에는 실제 이미지가 없다
  currentFile = null;
  showResult(example.result, 'example', example.file);
}

// --- 서버가 알려 준 한도를 안내 문구에 반영 ---------------------------------------

function applyConfig() {
  const types = config.content_types.map(typeLabel).join(', ');
  const maxSize = formatBytes(config.max_upload_bytes);
  const side = Math.floor(Math.sqrt(config.max_pixels));

  $('file-input').accept = config.content_types.join(',');
  $('limits').textContent = `${types} · 최대 ${maxSize} · 가로세로 ${config.min_side}px 이상`;
  $('faq-limits').textContent =
    `${types} 형식의 이미지를 최대 ${maxSize}까지 올릴 수 있습니다. `
    + `가로와 세로가 모두 ${config.min_side}px 이상이어야 하고, `
    + `전체 크기는 약 ${Math.round(config.max_pixels / 10000)}만 화소(예: ${side} × ${side})까지 받습니다.`;

  const storage = config.upload_flow
    ? `올린 이미지는 검사용 저장소에 보관됐다가 하루쯤 뒤에 자동으로 지워지고, 검사 결과 기록은 ${config.job_retention_days}일 뒤에 지워집니다.`
    : '올린 이미지는 검사에만 쓰고, 검사가 끝나면 서버에 남기지 않습니다.';
  $('faq-storage').textContent = storage;
  $('storage-note').textContent = `${storage} 실습용 서비스이니 민감한 이미지는 올리지 마세요.`;
}

// --- 누르고 끌어다 놓는 일 받기 ---------------------------------------------------

function listen() {
  const dropzone = $('dropzone');
  const input = $('file-input');

  $('pick-button').addEventListener('click', (event) => {
    event.stopPropagation(); // 아래 dropzone의 click과 겹쳐 파일 창이 두 번 뜨지 않게
    input.click();
  });
  dropzone.addEventListener('click', () => input.click());
  input.addEventListener('click', (event) => event.stopPropagation());
  input.addEventListener('change', () => {
    const [file] = input.files;
    input.value = ''; // 같은 파일을 다시 골라도 change가 나게
    if (file) accept(file);
  });

  for (const type of ['dragenter', 'dragover']) {
    dropzone.addEventListener(type, (event) => {
      event.preventDefault();
      dropzone.classList.add('is-dragging');
    });
  }
  dropzone.addEventListener('dragleave', (event) => {
    if (!dropzone.contains(event.relatedTarget)) dropzone.classList.remove('is-dragging');
  });
  dropzone.addEventListener('drop', (event) => {
    event.preventDefault();
    dropzone.classList.remove('is-dragging');
    const [file] = event.dataTransfer?.files ?? [];
    if (file) accept(file);
  });
  // 영역 밖에 떨어뜨렸을 때 브라우저가 그 이미지를 열면서 이 화면을 떠나지 않게 한다.
  for (const type of ['dragover', 'drop']) {
    window.addEventListener(type, (event) => event.preventDefault());
  }

  // 복사해 둔 이미지를 붙여 넣어도 된다. 고르는 화면일 때만.
  document.addEventListener('paste', (event) => {
    const [file] = event.clipboardData?.files ?? [];
    if (file && !$('view-pick').hidden) accept(file);
  });

  for (const button of document.querySelectorAll('[data-example]')) {
    button.addEventListener('click', () => showExample(button.dataset.example));
  }
  $('cancel-button').addEventListener('click', backToPick);
  $('again-button').addEventListener('click', backToPick);
  $('other-button').addEventListener('click', backToPick);
  $('retry-button').addEventListener('click', () => {
    if (currentFile) check(currentFile);
    else backToPick();
  });
}

listen();
applyConfig(); // 우선 기본값으로 채우고
loadConfig((url) => fetch(url)).then((loaded) => {
  config = loaded; // 서버가 알려 준 값으로 바꾼다
  applyConfig();
});
