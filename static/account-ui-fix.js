/* Temporary UI policy while Firebase Email/Password is disabled.
   Keep Google sign-in only and move the floating account control away from
   the top navigation so it cannot cover 「投資教學」. */
(function () {
  function apply() {
    const button = document.getElementById('scAccountBtn');
    if (button) {
      button.style.setProperty('top', 'auto', 'important');
      button.style.setProperty('right', 'max(12px, env(safe-area-inset-right))', 'important');
      button.style.setProperty('bottom', 'max(16px, env(safe-area-inset-bottom))', 'important');
      button.style.setProperty('z-index', '2147483000', 'important');
    }

    ['scEmail', 'scPassword', 'scEmailLogin', 'scEmailSignup', 'scResetPassword']
      .forEach(function (id) {
        const el = document.getElementById(id);
        if (el) el.style.setProperty('display', 'none', 'important');
      });

    const signup = document.getElementById('scEmailSignup');
    if (signup && signup.parentElement && signup.parentElement.classList.contains('sc-ac-row')) {
      signup.parentElement.style.setProperty('display', 'none', 'important');
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', apply, { once: true });
  } else {
    apply();
  }

  // account.js creates its UI asynchronously; retry briefly so this also works
  // when module loading/network timing changes.
  let tries = 0;
  const timer = setInterval(function () {
    apply();
    tries += 1;
    if (document.getElementById('scAccountBtn') || tries >= 20) clearInterval(timer);
  }, 250);
})();
