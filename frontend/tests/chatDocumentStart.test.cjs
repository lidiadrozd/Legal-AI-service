const { readFileSync } = require('node:fs');
const assert = require('node:assert/strict');
const ts = require('typescript');

function compile(file, requireMock) {
  const source = readFileSync(new URL(file, `file://${__filename.replaceAll('\\', '/')}`), 'utf8');
  const code = ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020,
  } }).outputText;
  const module = { exports: {} };
  new Function('exports', 'module', 'require', code)(module.exports, module, requireMock);
  return module.exports;
}
const routing = compile('../src/utils/documentInterview.ts');

// Execute the actual page's event handler with deterministic hook/API adapters.
// Effects are not needed: the regression is the missing refresh when the route
// does not change, so the start handler must hydrate the persisted result itself.
function pageHarness({ initialPhase = null, scenario = null, failSidebar = false, failStartOnce = false } = {}) {
  let route = '20';
  let cursor = 0;
  const hooks = [];
  let started = false;
  const calls = { starts: [], opens: [], navigations: [], additions: [], streams: [], toasts: [], reads: [] };
  const oldMessage = { id: '1', chat_id: '20', role: 'user', content: 'Долг 150000 рублей.' };
  const chat = { id: '20', title: 'Моё дело', user_id: '1', message_count: 1, created_at: '', updated_at: '' };
  const store = {
    chats: [chat], activeChat: chat, messages: [oldMessage], isStreaming: false,
    addChat(value) { calls.additions.push(value); this.chats.unshift(value); },
    setActiveChat(value) { this.activeChat = value; },
    appendMessage(value) { this.messages.push(value); },
  };
  const useChatStore = (selector) => selector(store);
  useChatStore.getState = () => store;
  const documentsApi = {
    async getInterview(id) {
      calls.reads.push(id);
      if (!started && !initialPhase) throw { response: { status: 404 } };
      return { phase: started ? 'collecting' : initialPhase, scenario: started ? 'claim_debt_loan' : scenario,
        text_package: {}, document_title: started ? 'Иск о взыскании долга' : 'Претензия' };
    },
    async startInterview(payload) {
      calls.starts.push(payload);
      if (failStartOnce && calls.starts.length === 1) throw { code: 'ETIMEDOUT' };
      started = true;
      return { chat_id: 20, resumed: true };
    },
  };
  const useChat = () => ({
    async loadChats() { if (failSidebar) throw Error('sidebar failed'); },
    async openChat(id) {
      calls.opens.push(id);
      if (store.activeChat.id !== id) return;
      store.messages = [oldMessage,
        { id: '2', chat_id: id, role: 'user', content: calls.starts.at(-1).prompt },
        { id: '3', chat_id: id, role: 'assistant', content: 'Как зовут должника?' },
      ];
    },
  });
  const styled = new Proxy(() => () => 'Styled', { get: () => () => 'Styled' });
  const modules = {
    react: {
      useState(initial) {
        const index = cursor++;
        if (!(index in hooks)) hooks[index] = initial;
        return [hooks[index], (value) => { hooks[index] = typeof value === 'function' ? value(hooks[index]) : value; }];
      },
      useRef(initial) {
        const index = cursor++;
        if (!(index in hooks)) hooks[index] = { current: initial };
        return hooks[index];
      },
      useEffect() {}, useCallback: (callback) => callback,
    },
    'react/jsx-runtime': { jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }) },
    'react-router-dom': { useParams: () => ({ chatId: route }), useNavigate: () => (...args) => calls.navigations.push(args), Link: 'Link' },
    'styled-components': { default: styled },
    'lucide-react': { FileText: 'FileText' },
    '@/components/chat/ChatWindow': { ChatWindow: 'ChatWindow' },
    '@/components/chat/MessageInput': { MessageInput: 'MessageInput' },
    '@/hooks/useChat': { useChat },
    '@/hooks/useSSE': { useSSE: () => ({ stream: async (request) => calls.streams.push(request), cancel() {} }) },
    '@/store/chatStore': { useChatStore },
    '@/api/chat': { chatApi: {} },
    '@/api/documents': { documentsApi },
    '@/store/uiStore': { useUIStore: (selector) => selector({ addToast: (toast) => calls.toasts.push(toast) }) },
    '@/utils/apiError': { getApiErrorMessage: (_error, fallback) => fallback },
    '@/utils/documentInterview': routing,
  };
  const Page = compile('../src/pages/Chat/ChatPage.tsx', (name) => {
    if (!(name in modules)) throw Error(`Unexpected module ${name}`);
    return modules[name];
  }).default;
  function render() { cursor = 0; return Page(); }
  function find(node, type) {
    if (!node || typeof node !== 'object') return null;
    if (node.type === type) return node;
    for (const child of [node.props?.children].flat(Infinity)) {
      const result = find(child, type);
      if (result) return result;
    }
    return null;
  }
  return { calls, store, documentsApi, render, send: (text) => find(render(), 'MessageInput').props.onSend(text) };
}

(async () => {
  for (const initialPhase of [null, 'ready', 'cancelled']) {
    const app = pageHarness({ initialPhase, scenario: 'pretense_debt_loan', failSidebar: true });
    await app.send('Составь иск');
    assert.equal(app.calls.starts.length, 1);
    assert.equal(app.calls.starts[0].chat_id, 20);
    assert.match(app.calls.starts[0].start_request_id, /^[0-9a-f-]{36}$/);
    assert.deepEqual(app.calls.opens, ['20']);
    assert.equal(app.calls.reads.length, 2);
    assert.deepEqual(app.calls.additions, []);
    assert.deepEqual(app.calls.navigations, []);
    assert.deepEqual(app.calls.streams, []);
    assert.equal(app.store.chats.length, 1);
    assert.equal(app.store.activeChat.title, 'Моё дело');
    assert.equal(app.store.messages.length, 3);
    assert.equal(app.store.messages[0].content, 'Долг 150000 рублей.');
    assert.match(JSON.stringify(app.render()), /Иск о взыскании долга/);
  }
  const collecting = pageHarness({ initialPhase: 'collecting', scenario: 'pretense_debt_loan' });
  await collecting.send('Составь иск');
  assert.equal(collecting.calls.starts.length, 0);
  assert.equal(collecting.calls.streams.length, 1);
  const conflict = pageHarness({ initialPhase: 'collecting', scenario: 'pretense_debt_loan' });
  conflict.documentsApi.startInterview = async (payload) => {
    conflict.calls.starts.push(payload);
    throw { response: { status: 409, data: { detail: 'Сначала завершите текущую подготовку.' } } };
  };
  const beforeConflict = JSON.stringify(conflict.store);
  await conflict.send('Другой случай: составь претензию на 40000 рублей');
  assert.equal(conflict.calls.starts.length, 1);
  assert.equal(conflict.calls.streams.length, 0);
  assert.equal(conflict.calls.opens.length, 0);
  assert.equal(conflict.calls.navigations.length, 0);
  assert.equal(conflict.calls.toasts.length, 1);
  assert.equal(JSON.stringify(conflict.store), beforeConflict);
  const ready = pageHarness({ initialPhase: 'ready', scenario: 'claim_debt_loan' });
  await ready.send('Составь иск');
  assert.equal(ready.calls.starts.length, 0);
  assert.equal(ready.calls.streams.length, 1);
  const retry = pageHarness({ failStartOnce: true });
  await retry.send('Составь иск');
  await retry.send('Составь иск');
  assert.equal(retry.calls.starts.length, 2);
  assert.equal(retry.calls.starts[0].start_request_id, retry.calls.starts[1].start_request_id);
  assert.equal(retry.calls.additions.length, 0);
  assert.equal(retry.store.messages.length, 3);
  const unavailable = pageHarness();
  unavailable.documentsApi.getInterview = async () => { throw { response: { status: 503 } }; };
  await unavailable.send('Составь иск');
  assert.equal(unavailable.calls.starts.length, 0);
  assert.equal(unavailable.calls.streams.length, 0);
  assert.equal(unavailable.store.messages.length, 1);
  assert.equal(unavailable.calls.toasts.length, 1);
  console.log('Chat document start, same-route hydration, and lookup failure scenarios passed');
})().catch((error) => { console.error(error); process.exitCode = 1; });
