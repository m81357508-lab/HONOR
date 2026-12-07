let translations = {};

async function loadTranslations() {
  try {
    const res = await fetch('/static/translations.json');
    translations = await res.json();
    const savedLang = localStorage.getItem('lang') || 'ru';
    setLanguage(savedLang);
  } catch (e) {
    console.error('Failed to load translations:', e);
  }
}

function setLanguage(lang) {
  if (!translations[lang]) return;
  localStorage.setItem('lang', lang);
  document.documentElement.lang = lang;

  document.querySelectorAll('.lang-btn').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.lang === lang);
  });

  document.querySelectorAll('[data-i18n]').forEach((el) => {
    const key = el.getAttribute('data-i18n');
    if (translations[lang][key]) {
      el.textContent = translations[lang][key];
    }
  });

  document.querySelectorAll('[data-i18n-placeholder]').forEach((el) => {
    const key = el.getAttribute('data-i18n-placeholder');
    if (translations[lang][key]) {
      el.placeholder = translations[lang][key];
    }
  });
}

function t(key) {
  const lang = localStorage.getItem('lang') || 'ru';
  return translations[lang]?.[key] || key;
}

document.addEventListener('DOMContentLoaded', loadTranslations);
