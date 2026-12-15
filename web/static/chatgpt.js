// TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
/* Credentials stay in the local Python process; this UI sees status and model names. */
(() => {
  const panel = document.getElementById('chatgpt-connection');
  const status = document.getElementById('chatgpt-status');
  const login = document.getElementById('chatgpt-login');
  const refresh = document.getElementById('chatgpt-refresh');
  const verify = document.getElementById('chatgpt-verify');
  const disconnect = document.getElementById('chatgpt-disconnect');
  let timer = null;
  let loaded = false;
  let loading = null;
  const chosen = () => document.getElementById('cfg-provider').value === 'chatgpt';

  async function api(path, method = 'GET', data = {}) {
    const options = method === 'GET' ? {} : {
      method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
    };
    const response = await fetch('/api/chatgpt/' + path, options);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || '连接失败，请重试。');
    return result;
  }

  function disableModels(disabled) {
    if (!chosen()) return;
    ['quick', 'deep'].forEach(mode => {
      const select = document.getElementById(`cfg-${mode}-model`);
      select.disabled = disabled;
      if (disabled) select.replaceChildren();
    });
  }

  async function loadModels() {
    if (loading) return loading;
    loading = (async () => {
      const data = await api('models');
      const provider = providerData.find(p => p.key === 'chatgpt');
      if (!provider) return;
      provider.models = {quick: data.models, deep: data.models};
      if (chosen()) {
        ['quick', 'deep'].forEach(mode => {
          const select = document.getElementById(`cfg-${mode}-model`);
          const previous = data.models.some(m => m.value === select.value)
            ? select.value : (provider.defaults || {})[mode];
          select.replaceChildren(...data.models.map(m => {
            const option = document.createElement('option');
            option.value = m.value; option.textContent = m.label;
            return option;
          }));
          if (data.models.some(m => m.value === previous)) select.value = previous;
          select.disabled = false;
        });
      }
      loaded = true;
    })();
    try { await loading; } finally { loading = null; }
  }

  async function checkStatus() {
    try {
      const data = await api('status');
      const connected = data.connected && data.plan_enabled;
      login.textContent = connected ? '重新登录 ChatGPT' : 'Continue with ChatGPT';
      refresh.hidden = verify.hidden = disconnect.hidden = !connected;
      if (connected) {
        status.textContent = `已连接 ${data.email || 'ChatGPT'} · 使用订阅额度`;
        if (!loaded) await loadModels();
        if (timer) clearInterval(timer);
        timer = null;
      } else {
        loaded = false;
        disableModels(true);
        status.textContent = data.error || (data.pending ? '等待在 OpenAI 页面完成登录与套餐授权…' : '尚未连接。请登录并授权使用你的 ChatGPT 套餐。');
        if (!data.pending && timer) { clearInterval(timer); timer = null; }
      }
    } catch (error) { status.textContent = error.message; }
  }

  window.onChatGPTProviderChange = provider => {
    panel.hidden = provider !== 'chatgpt';
    ['quick', 'deep'].forEach(mode => { document.getElementById(`cfg-${mode}-model`).disabled = false; });
    if (provider === 'chatgpt') {
      // updateModels finishes synchronously before the network status returns.
      loaded = false;
      checkStatus();
    }
  };

  login.addEventListener('click', async () => {
    const popup = window.open('about:blank', '_blank');
    login.disabled = true;
    try {
      const data = await api('login', 'POST', {restart: true});
      if (popup) popup.location.href = data.url;
      else window.location.assign(data.url);
      status.textContent = '请在 OpenAI 页面完成登录与套餐授权…';
      if (timer) clearInterval(timer);
      timer = setInterval(checkStatus, 2500);
    } catch (error) {
      if (popup) popup.close();
      status.textContent = error.message;
    } finally { login.disabled = false; }
  });
  refresh.addEventListener('click', async () => {
    refresh.disabled = true;
    try { await loadModels(); status.textContent = '账号模型列表已更新 · 使用订阅额度'; }
    catch (error) { status.textContent = error.message; }
    finally { refresh.disabled = false; }
  });
  verify.addEventListener('click', async () => {
    verify.disabled = true;
    status.textContent = '正在用所选深度模型发送一条短测试请求…';
    try {
      const result = await api('verify', 'POST', {model: document.getElementById('cfg-deep-model').value});
      status.textContent = `连接测试成功 · ${result.model} · 使用订阅额度`;
    } catch (error) { status.textContent = error.message; }
    finally { verify.disabled = false; }
  });
  disconnect.addEventListener('click', async () => {
    disconnect.disabled = true;
    try { await api('disconnect', 'POST'); loaded = false; await checkStatus(); }
    catch (error) { status.textContent = error.message; }
    finally { disconnect.disabled = false; }
  });
})();
