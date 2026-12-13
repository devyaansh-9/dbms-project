/* ─────────────────────────────────────────────────────────
   Nova — Neurology Assistant Chatbot Widget
   Floating widget: text chat + voice (Web Speech API, no external
   AI service/API key — ASR & TTS run natively in the browser).
   Injects its own DOM/CSS so a single <script> include is enough.
───────────────────────────────────────────────────────── */
(function () {
  const LANG_KEY = 'neuro_chat_lang';

  // Session lives only in memory: the widget mounts once per real page
  // load and persists across in-app SPA navigation (index.html never
  // reloads while switching sidebar pages), so this is enough continuity
  // for a single screening visit without needing to reconstruct chat
  // history bubbles after a hard refresh.
  let sessionId = null;
  let uiLang = localStorage.getItem(LANG_KEY) || 'en';
  let ttsEnabled = true;
  let recognizing = false;
  let recognizer = null;

  const STR = {
    en: { title: 'Nova — Neurology Assistant', placeholder: 'Type your message…', send: 'Send',
          listening: 'Listening…', speakOn: '🔊 Voice on', speakOff: '🔇 Voice off',
          lowConfidence: '(low confidence — please check before sending)', newChat: '+ New',
          attachTitle: 'Attach a medical record (PDF/JPG/PNG/DOC, max 10MB)',
          attachUploading: 'Uploading {name}…',
          attachSuccess: '📎 Attached "{name}" — the doctor will see this with your report.',
          attachDetected: "I've picked up some details from it ({fields}) — I won't ask about those again.",
          attachTooLarge: '⚠️ "{name}" is too large (max 10MB).',
          attachBadType: '⚠️ "{name}" isn\'t a supported file type (PDF, JPG, PNG, DOC, DOCX only).',
          attachError: '⚠️ Could not attach "{name}" — please try again.' },
    hi: { title: 'नोवा — न्यूरोलॉजी सहायक', placeholder: 'अपना संदेश लिखें…', send: 'भेजें',
          listening: 'सुन रही हूं…', speakOn: '🔊 आवाज़ चालू', speakOff: '🔇 आवाज़ बंद',
          lowConfidence: '(कम स्पष्टता — भेजने से पहले जांच लें)', newChat: '+ नई बातचीत',
          attachTitle: 'मेडिकल रिकॉर्ड संलग्न करें (PDF/JPG/PNG/DOC, अधिकतम 10MB)',
          attachUploading: '{name} अपलोड हो रहा है…',
          attachSuccess: '📎 "{name}" संलग्न किया गया — डॉक्टर इसे आपकी रिपोर्ट के साथ देखेंगे।',
          attachDetected: 'मैंने इससे कुछ विवरण ले लिए हैं ({fields}) — मैं इनके बारे में दोबारा नहीं पूछूंगी।',
          attachTooLarge: '⚠️ "{name}" बहुत बड़ी है (अधिकतम 10MB)।',
          attachBadType: '⚠️ "{name}" समर्थित फ़ाइल प्रकार नहीं है (केवल PDF, JPG, PNG, DOC, DOCX)।',
          attachError: '⚠️ "{name}" संलग्न नहीं हो सकी — कृपया पुनः प्रयास करें।' },
  };

  function t(key) { return (STR[uiLang] || STR.en)[key]; }
  function tf(key, vars) {
    let s = t(key);
    for (const k in vars) s = s.replace(`{${k}}`, vars[k]);
    return s;
  }

  // ── Inject CSS ────────────────────────────────────────
  const style = document.createElement('style');
  style.textContent = `
    .nova-fab {
      position: fixed; bottom: 24px; right: 24px; width: 60px; height: 60px;
      border-radius: 50%; background: linear-gradient(135deg,#0891b2,#22d3ee);
      display: flex; align-items: center; justify-content: center; cursor: pointer;
      box-shadow: 0 8px 24px rgba(8,145,178,0.4); z-index: 9998; font-size: 28px;
      border: none; transition: transform 0.2s ease;
    }
    .nova-fab:hover { transform: scale(1.08); }
    .nova-fab .nova-badge {
      position: absolute; top: -4px; right: -4px; background: #ef4444; color: #fff;
      font-size: 10px; font-weight: 700; border-radius: 50%; width: 18px; height: 18px;
      display: none; align-items: center; justify-content: center;
    }
    .nova-panel {
      position: fixed; bottom: 96px; right: 24px; width: 380px; max-width: calc(100vw - 32px);
      height: 560px; max-height: calc(100vh - 130px); background: #fff; border-radius: 20px;
      box-shadow: 0 20px 60px rgba(0,0,0,0.25); z-index: 9999; display: none;
      flex-direction: column; overflow: hidden; font-family: 'Inter', sans-serif;
    }
    .nova-panel.open { display: flex; }
    .nova-header {
      background: linear-gradient(135deg,#0f172a,#0891b2); color: #fff; padding: 14px 16px;
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
    }
    .nova-header h4 { margin: 0; font-size: 0.95rem; font-weight: 700; }
    .nova-header-actions { display: flex; align-items: center; gap: 6px; }
    .nova-header-actions button {
      background: rgba(255,255,255,0.15); border: none; color: #fff; border-radius: 8px;
      padding: 4px 8px; font-size: 0.7rem; cursor: pointer; font-weight: 600;
    }
    .nova-header-actions button:hover { background: rgba(255,255,255,0.28); }
    .nova-close { background: transparent !important; font-size: 1rem !important; padding: 0 4px !important; }
    .nova-body { flex: 1; overflow-y: auto; padding: 14px; background: #f8fafc; }
    .nova-msg { max-width: 82%; margin-bottom: 10px; padding: 9px 13px; border-radius: 14px;
      font-size: 0.83rem; line-height: 1.45; white-space: pre-wrap; word-wrap: break-word; }
    .nova-msg.bot { background: #e0f2fe; color: #0c4a6e; border-bottom-left-radius: 4px; }
    .nova-msg.user { background: #0891b2; color: #fff; margin-left: auto; border-bottom-right-radius: 4px; }
    .nova-msg.faq  { background: #fef3c7; color: #78350f; }
    .nova-typing { font-size: 0.75rem; color: #94a3b8; padding: 0 4px 6px; }
    .nova-footer { border-top: 1px solid #e2e8f0; padding: 10px; background: #fff; }
    .nova-lowconf { font-size: 0.68rem; color: #ef4444; padding: 0 2px 6px; }
    .nova-input-row { display: flex; gap: 6px; align-items: center; }
    .nova-input-row input[type=text] {
      flex: 1; border: 1px solid #e2e8f0; border-radius: 999px; padding: 9px 14px;
      font-size: 0.82rem; outline: none;
    }
    .nova-input-row input[type=text]:focus { border-color: #0891b2; }
    .nova-btn-icon {
      border: none; background: #f1f5f9; width: 36px; height: 36px; border-radius: 50%;
      display: flex; align-items: center; justify-content: center; cursor: pointer; font-size: 1rem;
      flex-shrink: 0;
    }
    .nova-btn-icon.mic-on { background: #fee2e2; animation: nova-pulse 1s infinite; }
    .nova-btn-icon.send { background: #0891b2; color: #fff; }
    .nova-msg.attachment { background: #ecfdf5; color: #065f46; }
    .nova-msg.attachment.error { background: #fef2f2; color: #991b1b; }
    @keyframes nova-pulse { 0%,100%{box-shadow:0 0 0 0 rgba(239,68,68,0.5);} 50%{box-shadow:0 0 0 6px rgba(239,68,68,0);} }
    @media (max-width: 480px) {
      .nova-panel { right: 12px; left: 12px; width: auto; bottom: 88px; }
      .nova-fab { right: 16px; bottom: 16px; }
    }
  `;
  document.head.appendChild(style);

  // ── Inject DOM ────────────────────────────────────────
  const fab = document.createElement('button');
  fab.className = 'nova-fab';
  fab.title = 'Neurology Assistant';
  fab.innerHTML = `🧠<span class="nova-badge" id="nova-badge">1</span>`;
  document.body.appendChild(fab);

  const panel = document.createElement('div');
  panel.className = 'nova-panel';
  panel.innerHTML = `
    <div class="nova-header">
      <h4 id="nova-title">${t('title')}</h4>
      <div class="nova-header-actions">
        <button id="nova-lang-toggle">${uiLang === 'en' ? 'हिंदी' : 'English'}</button>
        <button id="nova-tts-toggle">${ttsEnabled ? t('speakOn') : t('speakOff')}</button>
        <button id="nova-restart">${t('newChat')}</button>
        <button class="nova-close" id="nova-close">✕</button>
      </div>
    </div>
    <div class="nova-body" id="nova-body"></div>
    <div class="nova-footer">
      <div class="nova-lowconf" id="nova-lowconf" style="display:none">${t('lowConfidence')}</div>
      <div class="nova-input-row">
        <button class="nova-btn-icon" id="nova-attach" title="${t('attachTitle')}">📎</button>
        <input type="file" id="nova-file-input" accept=".pdf,.jpg,.jpeg,.png,.doc,.docx" hidden />
        <button class="nova-btn-icon" id="nova-mic" title="Voice input">🎤</button>
        <input type="text" id="nova-input" placeholder="${t('placeholder')}" autocomplete="off" />
        <button class="nova-btn-icon send" id="nova-send" title="Send">➤</button>
      </div>
    </div>
  `;
  document.body.appendChild(panel);

  const bodyEl = panel.querySelector('#nova-body');
  const inputEl = panel.querySelector('#nova-input');
  const lowconfEl = panel.querySelector('#nova-lowconf');

  function addMsg(text, who) {
    const div = document.createElement('div');
    div.className = `nova-msg ${who}`;
    div.textContent = text;
    bodyEl.appendChild(div);
    bodyEl.scrollTop = bodyEl.scrollHeight;
    return div;
  }

  function speak(text) {
    if (!ttsEnabled || !('speechSynthesis' in window)) return;
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(text.replace(/[🗓️🧭🏥⏱️🕐✅👋🎤🔊🔇]/g, ''));
      utter.lang = uiLang === 'hi' ? 'hi-IN' : 'en-IN';
      utter.rate = 1;
      window.speechSynthesis.speak(utter);
    } catch (e) { /* speech synthesis unsupported — silently ignore */ }
  }

  async function startSession() {
    bodyEl.innerHTML = '';
    try {
      const res = await fetch('/api/chatbot/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ language: uiLang })
      });
      const data = await res.json();
      sessionId = data.session_id;
      addMsg(data.reply, 'bot');
      speak(data.reply);
    } catch (e) {
      addMsg('⚠️ Could not connect to the assistant. Please check the server is running.', 'bot');
    }
  }

  async function sendMessage(text) {
    if (!text || !text.trim()) return;
    addMsg(text, 'user');
    inputEl.value = '';
    lowconfEl.style.display = 'none';

    const typing = document.createElement('div');
    typing.className = 'nova-typing';
    typing.textContent = '…';
    bodyEl.appendChild(typing);
    bodyEl.scrollTop = bodyEl.scrollHeight;

    try {
      if (!sessionId) await startSession();
      const res = await fetch('/api/chatbot/message', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId, message: text })
      });
      typing.remove();
      if (!res.ok) {
        // Session may have expired server-side — start fresh transparently
        sessionId = null;
        addMsg('Let’s start over.', 'bot');
        await startSession();
        return;
      }
      const data = await res.json();
      if (data.language && data.language !== uiLang) {
        uiLang = data.language;
        localStorage.setItem(LANG_KEY, uiLang);
        refreshStaticText();
      }
      addMsg(data.reply, 'bot');
      speak(data.reply);
    } catch (e) {
      typing.remove();
      addMsg('⚠️ Connection error — please try again.', 'bot');
    }
  }

  const ALLOWED_EXT = ['.pdf', '.jpg', '.jpeg', '.png', '.doc', '.docx'];
  const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;

  async function uploadDocument(file) {
    if (!file) return;
    const ext = '.' + (file.name.split('.').pop() || '').toLowerCase();
    if (!ALLOWED_EXT.includes(ext)) {
      addMsg(tf('attachBadType', { name: file.name }), 'bot attachment error');
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      addMsg(tf('attachTooLarge', { name: file.name }), 'bot attachment error');
      return;
    }
    if (!sessionId) await startSession();

    const notice = addMsg(tf('attachUploading', { name: file.name }), 'bot attachment');
    try {
      const form = new FormData();
      form.append('session_id', sessionId);
      form.append('file', file);
      const res = await fetch('/api/chatbot/documents', { method: 'POST', body: form });
      if (!res.ok) throw new Error('upload failed');
      const data = await res.json();
      let text = tf('attachSuccess', { name: file.name });
      const fields = data.extracted_fields || {};
      if (Object.keys(fields).length) {
        const summary = Object.entries(fields).map(([k, v]) => `${k}: ${v}`).join(', ');
        text += ' ' + tf('attachDetected', { fields: summary });
      }
      notice.textContent = text;
    } catch (e) {
      notice.classList.add('error');
      notice.textContent = tf('attachError', { name: file.name });
    }
  }

  function refreshStaticText() {
    panel.querySelector('#nova-title').textContent = t('title');
    panel.querySelector('#nova-lang-toggle').textContent = uiLang === 'en' ? 'हिंदी' : 'English';
    panel.querySelector('#nova-tts-toggle').textContent = ttsEnabled ? t('speakOn') : t('speakOff');
    panel.querySelector('#nova-restart').textContent = t('newChat');
    inputEl.placeholder = t('placeholder');
    lowconfEl.textContent = t('lowConfidence');
    panel.querySelector('#nova-attach').title = t('attachTitle');
  }

  // ── Speech Recognition (ASR) ────────────────────────────
  const SpeechRecognitionCtor = window.SpeechRecognition || window.webkitSpeechRecognition;
  const micBtn = panel.querySelector('#nova-mic');

  if (!SpeechRecognitionCtor) {
    micBtn.style.opacity = '0.35';
    micBtn.title = 'Voice input not supported in this browser (try Chrome)';
  } else {
    recognizer = new SpeechRecognitionCtor();
    recognizer.continuous = false;
    recognizer.interimResults = false;
    recognizer.maxAlternatives = 1;

    micBtn.addEventListener('click', () => {
      if (recognizing) { recognizer.stop(); return; }
      recognizer.lang = uiLang === 'hi' ? 'hi-IN' : 'en-IN';
      try { recognizer.start(); } catch (e) { /* already started */ }
    });

    recognizer.addEventListener('start', () => {
      recognizing = true;
      micBtn.classList.add('mic-on');
      inputEl.placeholder = t('listening');
    });

    recognizer.addEventListener('end', () => {
      recognizing = false;
      micBtn.classList.remove('mic-on');
      inputEl.placeholder = t('placeholder');
    });

    recognizer.addEventListener('error', () => {
      recognizing = false;
      micBtn.classList.remove('mic-on');
    });

    // Fallback / low-confidence handling per spec: if the browser isn't
    // confident in the transcript, place it in the box for the patient to
    // review/edit instead of auto-sending it straight to the dialogue engine.
    recognizer.addEventListener('result', (event) => {
      const result = event.results[0][0];
      const transcript = result.transcript;
      const confidence = result.confidence || 0;
      inputEl.value = transcript;
      if (confidence && confidence < 0.6) {
        lowconfEl.style.display = 'block';
      } else {
        lowconfEl.style.display = 'none';
        sendMessage(transcript);
      }
    });
  }

  // ── Wiring ───────────────────────────────────────────
  fab.addEventListener('click', () => {
    panel.classList.add('open');
    fab.querySelector('.nova-badge').style.display = 'none';
    if (!sessionId) startSession();
    inputEl.focus();
  });
  panel.querySelector('#nova-close').addEventListener('click', () => panel.classList.remove('open'));
  panel.querySelector('#nova-send').addEventListener('click', () => sendMessage(inputEl.value));
  inputEl.addEventListener('keydown', (e) => { if (e.key === 'Enter') sendMessage(inputEl.value); });
  panel.querySelector('#nova-tts-toggle').addEventListener('click', () => {
    ttsEnabled = !ttsEnabled;
    refreshStaticText();
    if (!ttsEnabled && 'speechSynthesis' in window) window.speechSynthesis.cancel();
  });
  panel.querySelector('#nova-lang-toggle').addEventListener('click', () => {
    uiLang = uiLang === 'en' ? 'hi' : 'en';
    localStorage.setItem(LANG_KEY, uiLang);
    refreshStaticText();
  });
  panel.querySelector('#nova-restart').addEventListener('click', () => {
    sessionId = null;
    startSession();
  });
  const fileInput = panel.querySelector('#nova-file-input');
  panel.querySelector('#nova-attach').addEventListener('click', () => fileInput.click());
  fileInput.addEventListener('change', () => {
    if (fileInput.files && fileInput.files[0]) uploadDocument(fileInput.files[0]);
    fileInput.value = '';
  });
})();
