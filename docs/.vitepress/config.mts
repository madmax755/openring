import { defineConfig, type DefaultTheme } from 'vitepress'

// The landing page (site/) lives at /openring/, these docs at /openring/docs/.
// See .github/workflows/pages.yml for how both are put together.
const SITE = 'https://madmax755.github.io/openring/'
const REPO = 'https://github.com/madmax755/openring'
const DOCS_BASE = '/openring/docs/'

function sidebarEn(): DefaultTheme.SidebarItem[] {
  return [
    {
      text: 'Getting started',
      items: [
        { text: 'Introduction', link: '/' },
        { text: 'Installation', link: '/guide/installation' },
        { text: 'Phone setup', link: '/guide/phone' },
        { text: 'Exposing openring', link: '/guide/exposing' },
        { text: 'Updating & backups', link: '/guide/updating' },
        { text: 'Architecture', link: '/guide/architecture' },
        { text: 'FAQ', link: '/faq' },
      ],
    },
    {
      text: 'Configuration',
      items: [
        { text: 'Environment variables', link: '/configuration/environment' },
        { text: 'Settings in the web UI', link: '/configuration/settings' },
        { text: 'Ports & security', link: '/configuration/ports' },
      ],
    },
    {
      text: 'Guides',
      items: [
        { text: 'Live streaming', link: '/guides/streaming' },
        { text: 'Recording & NAS', link: '/guides/recording' },
        { text: 'Push notifications', link: '/guides/notifications' },
        { text: 'Existing MQTT broker', link: '/guides/mqtt-broker' },
      ],
    },
    {
      text: 'Help',
      items: [
        { text: 'Troubleshooting', link: '/troubleshooting' },
        { text: 'Development', link: '/development' },
      ],
    },
  ]
}

function sidebarDe(): DefaultTheme.SidebarItem[] {
  return [
    {
      text: 'Erste Schritte',
      items: [
        { text: 'Einführung', link: '/de/' },
        { text: 'Installation', link: '/de/guide/installation' },
        { text: 'Aktualisieren', link: '/de/guide/updating' },
        { text: 'Architektur', link: '/de/guide/architecture' },
      ],
    },
    {
      text: 'Konfiguration',
      items: [
        { text: 'Umgebungsvariablen', link: '/de/configuration/environment' },
        { text: 'Einstellungen in der Weboberfläche', link: '/de/configuration/settings' },
        { text: 'Ports & Sicherheit', link: '/de/configuration/ports' },
      ],
    },
    {
      text: 'Anleitungen',
      items: [
        { text: 'Live-Streaming', link: '/de/guides/streaming' },
        { text: 'Aufnahmen & NAS', link: '/de/guides/recording' },
        { text: 'Push-Benachrichtigungen', link: '/de/guides/notifications' },
        { text: 'Eigener MQTT-Broker', link: '/de/guides/mqtt-broker' },
      ],
    },
    {
      text: 'Hilfe',
      items: [
        { text: 'Fehlerbehebung', link: '/de/troubleshooting' },
        { text: 'Entwicklung', link: '/de/development' },
      ],
    },
  ]
}

export default defineConfig({
  base: DOCS_BASE,
  title: 'openring',
  cleanUrls: true,
  lastUpdated: true,
  srcExclude: ['README.md'],

  head: [
    ['link', { rel: 'icon', type: 'image/png', href: DOCS_BASE + 'logo.png' }],
    ['meta', { name: 'theme-color', content: '#6366f1' }],
    ['meta', { property: 'og:image', content: SITE + 'webinterface.png' }],
  ],
  transformHead({ pageData }) {
    if (pageData.relativePath === '404.md') return
    const path = pageData.relativePath.replace(/(^|\/)index\.md$/, '$1').replace(/\.md$/, '')
    const url = new URL(DOCS_BASE + path, SITE).href
    return [
      ['link', { rel: 'canonical', href: url }],
      ['meta', { property: 'og:url', content: url }],
    ]
  },

  // Same key the landing page uses, so light/dark carries over between them.
  appearance: true,

  themeConfig: {
    logo: '/logo.png',
    socialLinks: [{ icon: 'github', link: REPO }],
    search: {
      provider: 'local',
      options: {
        // Don't keep the search term in sessionStorage (see site/datenschutz.html).
        disableQueryPersistence: true,
        locales: {
          de: {
            translations: {
              button: { buttonText: 'Suchen', buttonAriaLabel: 'Suchen' },
              modal: {
                displayDetails: 'Details anzeigen',
                resetButtonTitle: 'Suche zurücksetzen',
                backButtonTitle: 'Suche schließen',
                noResultsText: 'Keine Ergebnisse für',
                footer: { selectText: 'auswählen', navigateText: 'navigieren', closeText: 'schließen' },
              },
            },
          },
        },
      },
    },
  },

  locales: {
    root: {
      label: 'English',
      lang: 'en',
      description: 'Learn how to install and use openring, the self-hosted dashboard for Ring doorbells and cameras with live view, local recordings, push notifications and two-way talk.',
      themeConfig: {
        nav: [
          { text: 'Home', link: SITE, target: '_self', rel: '', noIcon: true },
          { text: 'Install', link: '/guide/installation', activeMatch: '^/guide/' },
          { text: 'Phone', link: '/guide/phone' },
          { text: 'FAQ', link: '/faq' },
          { text: 'Troubleshooting', link: '/troubleshooting' },
          { text: 'Changelog', link: REPO + '/blob/main/CHANGELOG.md' },
        ],
        sidebar: sidebarEn(),
        editLink: { pattern: REPO + '/edit/main/docs/:path', text: 'Edit this page on GitHub' },
        footer: {
          message: `MIT License · <a href="${SITE}datenschutz.html">Privacy policy</a> · Not affiliated with Ring LLC or Amazon.`,
        },
        outline: { level: [2, 3], label: 'On this page' },
      },
    },
    de: {
      label: 'Deutsch',
      lang: 'de',
      link: '/de/',
      description: 'Anleitungen zu Installation und Nutzung von openring, dem selbst gehosteten Dashboard für Ring-Klingeln und -Kameras mit Live-Bild, lokalen Aufnahmen und Push-Nachrichten.',
      themeConfig: {
        nav: [
          { text: 'Startseite', link: SITE, target: '_self', rel: '', noIcon: true },
          { text: 'Anleitung', link: '/de/guide/installation', activeMatch: '^/de/(guide|configuration|guides)/' },
          { text: 'Fehlerbehebung', link: '/de/troubleshooting' },
          { text: 'Changelog', link: REPO + '/blob/main/CHANGELOG.md' },
        ],
        sidebar: sidebarDe(),
        editLink: { pattern: REPO + '/edit/main/docs/:path', text: 'Diese Seite auf GitHub bearbeiten' },
        footer: {
          message: `MIT-Lizenz · <a href="${SITE}datenschutz.html">Datenschutz</a> · Keine Verbindung zu Ring LLC oder Amazon.`,
        },
        outline: { level: [2, 3], label: 'Auf dieser Seite' },
        docFooter: { prev: 'Vorherige Seite', next: 'Nächste Seite' },
        lastUpdated: { text: 'Zuletzt aktualisiert' },
        darkModeSwitchLabel: 'Design',
        lightModeSwitchTitle: 'Helles Design',
        darkModeSwitchTitle: 'Dunkles Design',
        sidebarMenuLabel: 'Menü',
        returnToTopLabel: 'Nach oben',
        langMenuLabel: 'Sprache ändern',
        notFound: {
          title: 'Seite nicht gefunden',
          quote: 'Diese Seite gibt es nicht – vielleicht hilft die Suche.',
          linkText: 'Zur Einführung',
        },
      },
    },
  },
})
