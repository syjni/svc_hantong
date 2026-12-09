const form = document.querySelector('#notice-editor');
const phonePreview = document.querySelector('#notice-phone-preview');
const textPreview = document.querySelector('#notice-text-preview');
const {title, body, building, starts_at: starts} = form.elements;

function startLabel(value) {
  const [year, month, day, hour, minute] = value.split(/[-T:]/).map(Number);
  const weekday = '일월화수목금토'[new Date(Date.UTC(year, month - 1, day)).getUTCDay()];
  return `${month}월 ${day}일(${weekday}) ${hour < 12 ? '오전' : '오후'} ${hour % 12 || 12}시` +
    (minute ? ` ${minute}분` : '');
}

function updatePreviews() {
  const noticeBody = body.value.trim();
  const ending = /[.!?。！？]$/.test(noticeBody) ? '' : '.';
  phonePreview.textContent = noticeBody
    ? `공지를 읽어 드릴게요. ${noticeBody}${ending}`
    : '내용을 입력하면 표시돼요.';

  const titleCharacters = Array.from(title.value.trim().replace(/\s+/g, ' '));
  if (!titleCharacters.length) {
    textPreview.textContent = '제목을 입력하면 표시돼요.';
    return;
  }
  const shortTitle = titleCharacters.length > 42
    ? titleCharacters.slice(0, 41).join('').trimEnd() + '…'
    : titleCharacters.join('');
  const scope = building.value ? `${building.value}동` : '단지 전체';
  const lines = [`[${form.dataset.complex}] ${scope} ${shortTitle}`];
  if (starts.value) lines.push(startLabel(starts.value));
  lines.push(`자세한 내용은 관리사무소 ${form.dataset.office}`);
  textPreview.textContent = lines.join('\n');
}

form.addEventListener('input', updatePreviews);
updatePreviews();
