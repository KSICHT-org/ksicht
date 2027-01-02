import * as Sentry from '@sentry/browser';

let initializedDsn = null;
let feedbackInstance = null;

function getColorScheme() {
    return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
}

function ensureSentryInitialized(dsn) {
    if (!dsn || initializedDsn === dsn) return;
    initializedDsn = dsn;

    Sentry.init({
        dsn,
        // Strictly feedback-only: no automatic JS error capture, tracing, or replay.
        defaultIntegrations: false,
        integrations: [],
        tracesSampleRate: 0,
    });
}

function getOrCreateFeedbackIntegration(options) {
    if (feedbackInstance) {
        return feedbackInstance;
    }

    feedbackInstance = Sentry.feedbackIntegration({
        autoInject: false,
        enableScreenshot: false,
        showBranding: false,
        colorScheme: getColorScheme(),
        showName: true,
        showEmail: true,
        isNameRequired: false,
        isEmailRequired: options.isEmailRequired,
        formTitle: options.formTitle,
        nameLabel: 'Jméno',
        namePlaceholder: 'Tvoje jméno',
        emailLabel: 'E-mail pro odpověď',
        emailPlaceholder: 'jmeno@example.com',
        messageLabel: 'Popis problému',
        messagePlaceholder: options.messagePlaceholder,
        submitButtonLabel: 'Odeslat hlášení',
        cancelButtonLabel: 'Zrušit',
        successMessageText: 'Děkujeme! Zpráva byla odeslána.',
        isRequiredLabel: '(povinné)',
    });
    Sentry.addIntegration(feedbackInstance);
    return feedbackInstance;
}

function applyUserContext(triggerEl) {
    const isHijacked = triggerEl.getAttribute('data-sentry-hijacked') === 'true';
    if (isHijacked) {
        Sentry.setUser(null);
        Sentry.setTag('hijacked', 'true');
        return;
    }

    const name = triggerEl.getAttribute('data-sentry-user-name') || '';
    const email = triggerEl.getAttribute('data-sentry-user-email') || '';
    if (name || email) {
        Sentry.setUser({ name: name || undefined, email: email || undefined });
    } else {
        Sentry.setUser(null);
    }
}

export async function openFeedbackForm(triggerEl, mode) {
    const dsn = triggerEl.getAttribute('data-sentry-dsn');
    if (!dsn) return;

    ensureSentryInitialized(dsn);
    applyUserContext(triggerEl);

    const isLoginMode = mode === 'login';
    if (isLoginMode) {
        Sentry.setTag('context', 'failed_login');
        const attempts = triggerEl.getAttribute('data-sentry-failed-attempts');
        if (attempts) {
            Sentry.setTag('failed_login_attempts', attempts);
        }
    } else {
        Sentry.setTag('context', 'user_report');
    }

    const feedback = getOrCreateFeedbackIntegration({
        isEmailRequired: isLoginMode,
        formTitle: isLoginMode ? 'Problém s přihlášením' : 'Nahlásit problém',
        messagePlaceholder: isLoginMode
            ? 'Popiš prosím, co se děje při pokusu o přihlášení.'
            : 'Co se stalo a co jsi očekával(a)?',
    });

    if (typeof feedback.setTheme === 'function') {
        feedback.setTheme(getColorScheme());
    }

    const form = await feedback.createForm({
        tags: isLoginMode ? { context: 'failed_login' } : { context: 'user_report' },
    });
    form.appendToDom();
    form.open();
}

export function openReportDialog(triggerEl) {
    const dsn = triggerEl.getAttribute('data-sentry-dsn');
    const eventId = triggerEl.getAttribute('data-sentry-event-id');
    if (!dsn || !eventId) return;

    ensureSentryInitialized(dsn);
    applyUserContext(triggerEl);

    const isHijacked = triggerEl.getAttribute('data-sentry-hijacked') === 'true';
    const user = isHijacked
        ? undefined
        : {
              name: triggerEl.getAttribute('data-sentry-user-name') || undefined,
              email: triggerEl.getAttribute('data-sentry-user-email') || undefined,
          };

    Sentry.showReportDialog({
        eventId,
        lang: 'cs',
        user,
        title: 'Něco se pokazilo',
        subtitle: 'Pomoz nám chybu rychleji opravit.',
        subtitle2: 'Popiš prosím, co jsi před chybou dělal(a).',
        labelName: 'Jméno',
        labelEmail: 'E-mail pro odpověď',
        labelComments: 'Co se stalo?',
        labelClose: 'Zavřít',
        labelSubmit: 'Odeslat',
        errorGeneric: 'Při odesílání zprávy došlo k chybě. Zkus to prosím znovu.',
        successMessage: 'Děkujeme! Zpráva byla odeslána.',
    });
}
