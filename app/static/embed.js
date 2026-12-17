// 워터마크 넣기 화면(/embed)에 붙이는 부분. 누르고 끌어다 놓는 일을 받아 embed-logic.mjs에 넘기고, 돌아온 것을 화면에 그린다.
//
// 화면은 세 가지 모습 가운데 하나만 보인다.
//   form     이미지와 값 고르기 (문제가 있으면 그 칸 아래에 알려 준다)
//   working  넣는 중
//   done     넣었음 (원본과 나란히 보여 주고 내려받게 한다)
//
// 서버나 파일에서 온 글자는 모두 textContent로만 넣는다. HTML로 해석될 일이 없다.
// API 키 칸은 서버에 삽입용 키가 설정돼 있을 때만 보인다(기본은 키 없이 열려 있다).
// 그때 API 키는 입력 칸에만 있다. 이 코드는 보낼 때 한 번 읽어 요청에 싣고, 어디에도 따로 적어 두지 않는다.
import { CheckError, DEFAULT_CONFIG, formatBytes, loadConfig, typeLabel } from './logic.mjs';
import {
  EmbedError,
  MAX_MESSAGE,
  dailyLimitNote,
  embedFileProblem,
  embedImage,
  embedMode,
  keyProblem,
  messageProblem,
  parseMessage,
} from './embed-logic.mjs';

const $ = (id) => document.getElementById(id);
const VIEWS = ['form', 'working', 'done'];
const FIELDS = { message: ['message-input', 'message-error'], key: ['key-input', 'key-error'] };

let config = DEFAULT_CONFIG;
let mode = embedMode(config);
let currentFile = null;
let controller = null; // "취소"에 쓴다
let originalUrl = null; // 고른 이미지의 미리 보기
let resultUrl = null; // 받은 결과의 미리 보기이자 내려받기 주소

// --- 화면 바꾸기 ----------------------------------------------------------------

function show(view) {
  for (const name of VIEWS) $(`view-${name}`).hidden = name !== view;
}

function fileLine(file) {
  return [typeLabel(file.type), formatBytes(file.size)].join(' · ');
}

function setFile(file) {
  currentFile = file;
  if (originalUrl) URL.revokeObjectURL(originalUrl);
  originalUrl = URL.createObjectURL(file); // 브라우저 안에서만 통하는 주소. 파일이 밖으로 나가지 않는다
  for (const id of ['picked-thumb', 'working-thumb', 'before-image']) $(id).src = originalUrl;
  for (const [name, meta] of [['picked-name', 'picked-meta'], ['working-name', 'working-meta']]) {
    $(name).textContent = file.name;
    $(meta).textContent = fileLine(file);
  }
  $('dropzone').hidden = true;
  $('picked').hidden = false;
}

function clearFile() {
  currentFile = null;
  if (originalUrl) URL.revokeObjectURL(originalUrl);
  originalUrl = null;
  for (const id of ['picked-thumb', 'working-thumb', 'before-image']) $(id).removeAttribute('src');
  $('picked').hidden = true;
  $('dropzone').hidden = false;
}

function clearResult() {
  if (resultUrl) URL.revokeObjectURL(resultUrl);
  resultUrl = null;
  $('after-image').removeAttribute('src');
  $('download-link').removeAttribute('href');
}

// --- 칸마다 알려 주기 ------------------------------------------------------------

function setProblem(errorId, text, inputId) {
  $(errorId).textContent = text ?? '';
  $(errorId).hidden = !text;
  if (inputId) {
    if (text) $(inputId).setAttribute('aria-invalid', 'true');
    else $(inputId).removeAttribute('aria-invalid');
  }
}

function clearProblems() {
  setProblem('file-error', null);
  setProblem('form-error', null);
  for (const [inputId, errorId] of Object.values(FIELDS)) setProblem(errorId, null, inputId);
}

/** 서버가 돌려준 문제를 그 칸 아래에 적고, 고칠 칸으로 초점을 옮긴다. */
function showFailure(error) {
  show('form');
  if (!(error instanceof CheckError)) {
    // 사용자에게 보여 주려고 쓴 문구가 아니다. 내용은 화면에 내보내지 않는다.
    console.error(error);
    setProblem('form-error', '알 수 없는 문제가 생겼습니다. 잠시 뒤 다시 시도해 주세요.');
    $('submit-button').focus();
    return;
  }
  const field = error instanceof EmbedError ? error.field : null;
  if (field === 'file') {
    setProblem('file-error', error.message);
    $('change-button').focus();
  } else if (FIELDS[field]) {
    // 키 칸 없이 보냈는데 서버가 키를 요구했다(설정을 받지 못했을 때). 이제부터 키 칸을 보여 준다.
    if (field === 'key') setMode('key');
    const [inputId, errorId] = FIELDS[field];
    setProblem(errorId, error.message, inputId);
    $(inputId).focus();
    if (field === 'key') $(inputId).select();
  } else {
    setProblem('form-error', error.message);
    $('submit-button').focus();
  }
}

// --- 고르기 --------------------------------------------------------------------

/** 고른 파일을 받는다. 올려 봐야 거절될 파일이면 올리지 않고 바로 알려 준다. */
function accept(file) {
  const problem = embedFileProblem(file, config);
  if (problem) {
    setProblem('file-error', problem);
    return;
  }
  setProblem('file-error', null);
  setProblem('form-error', null);
  setFile(file);
  $('message-input').focus();
}

// --- 넣기 ----------------------------------------------------------------------

async function submit() {
  clearProblems();

  // 문제가 있는 칸을 모두 표시하고, 그 가운데 맨 위 칸으로 초점을 옮긴다.
  const fileMissing = currentFile ? null : '워터마크를 넣을 이미지를 먼저 골라 주세요.';
  const messageIssue = messageProblem($('message-input').value);
  const keyIssue = keyProblem($('key-input').value, mode);
  setProblem('file-error', fileMissing);
  setProblem('message-error', messageIssue, 'message-input');
  setProblem('key-error', keyIssue, 'key-input');
  if (fileMissing) return void $('pick-button').focus();
  if (messageIssue) return void $('message-input').focus();
  if (keyIssue) return void $('key-input').focus();

  controller = new AbortController();
  const { signal } = controller;
  const file = currentFile;
  show('working');
  $('cancel-button').focus();

  try {
    const result = await embedImage(file, {
      message: parseMessage($('message-input').value),
      apiKey: mode === 'key' ? $('key-input').value : '',
      fetch: (url, options) => fetch(url, options),
      signal,
    });
    if (signal.aborted) return;
    showDone(result, file);
  } catch (error) {
    if (signal.aborted) return; // 취소했다. 화면은 이미 고르는 화면으로 돌아가 있다
    showFailure(error);
  }
}

function cancel() {
  controller?.abort();
  controller = null;
  show('form');
  $('submit-button').focus();
}

// --- 결과 그리기 ----------------------------------------------------------------

function showDone(result, file) {
  clearResult();
  resultUrl = URL.createObjectURL(result.blob);
  $('after-image').src = resultUrl;
  $('download-link').href = resultUrl;
  $('download-link').download = result.name; // 내려받을 때의 파일 이름

  $('done-summary').textContent = `${file.name}에 워터마크를 넣었습니다. 함께 담은 숫자는 ${result.message}입니다.`;
  $('done-name').textContent = result.name;
  $('done-meta').textContent = `PNG · ${formatBytes(result.blob.size)} · 담긴 숫자 ${result.message}`;

  show('done');
  $('done-title').focus();
}

function startOver() {
  clearResult();
  clearFile();
  clearProblems();
  show('form');
  $('pick-button').focus();
}

// --- 서버가 알려 준 값을 화면에 반영 ----------------------------------------------

function applyConfig() {
  const types = config.content_types.map(typeLabel).join(', ');
  $('file-input').accept = config.content_types.join(',');
  $('limits').textContent =
    `${types} · 최대 ${formatBytes(config.max_upload_bytes)} · 가로세로 ${config.min_side}px 이상`;
  $('message-hint').textContent =
    `0부터 ${MAX_MESSAGE}까지의 정수입니다. 확인 화면에서 "담긴 숫자"로 다시 읽힙니다. 정할 것이 없으면 0으로 둡니다.`;

  const note = dailyLimitNote(config);
  $('limit-note').textContent = note ?? '';
  $('limit-note').hidden = note === null;

  setMode(embedMode(config));
}

/** 키가 필요한 서버인지에 따라 키 칸과 그에 딸린 도움말을 보이거나 숨긴다. */
function setMode(next) {
  mode = next;
  $('key-field').hidden = mode !== 'key'; // 키 없이 열려 있는 서버에서는 칸을 보여 주지 않는다
  for (const element of document.querySelectorAll('.key-only')) element.hidden = mode !== 'key';
  for (const element of document.querySelectorAll('.open-only')) element.hidden = mode !== 'open';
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
  $('change-button').addEventListener('click', () => input.click());

  // 이미 고른 뒤에도 화면 어디에든 새 이미지를 떨어뜨리면 바꿀 수 있게, 영역 표시는 dropzone에만 하고 받기는 창 전체에서 한다.
  for (const type of ['dragenter', 'dragover']) {
    dropzone.addEventListener(type, () => dropzone.classList.add('is-dragging'));
  }
  dropzone.addEventListener('dragleave', (event) => {
    if (!dropzone.contains(event.relatedTarget)) dropzone.classList.remove('is-dragging');
  });
  window.addEventListener('dragover', (event) => event.preventDefault()); // 브라우저가 그 이미지를 열면서 화면을 떠나지 않게
  window.addEventListener('drop', (event) => {
    event.preventDefault();
    dropzone.classList.remove('is-dragging');
    const [file] = event.dataTransfer?.files ?? [];
    if (file && !$('view-form').hidden) accept(file);
  });

  // 복사해 둔 이미지를 붙여 넣어도 된다. 고르는 화면일 때만.
  document.addEventListener('paste', (event) => {
    const [file] = event.clipboardData?.files ?? [];
    if (file && !$('view-form').hidden) accept(file);
  });

  $('embed-form').addEventListener('submit', (event) => {
    event.preventDefault(); // 폼을 주소로 보내지 않는다. 요청은 submit()이 직접 만든다
    submit();
  });
  $('cancel-button').addEventListener('click', cancel);
  $('again-button').addEventListener('click', startOver);
}

listen();
applyConfig(); // 우선 기본값으로 채우고
loadConfig((url) => fetch(url)).then((loaded) => {
  config = loaded; // 서버가 알려 준 값으로 바꾼다
  applyConfig();
});
