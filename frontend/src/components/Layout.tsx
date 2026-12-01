import { Activity, ChevronDown, Globe2, Menu, Moon, Settings2, Sun, X } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { NavLink, useLocation } from 'react-router-dom'
import { useTheme } from '../theme-context'
import { languageOptions, tr, useI18n, type Language } from '../i18n'

import { workspace, workspacePages } from '../workspace'

export function Layout({ children }: { children: ReactNode }) {
  const [mobileOpen, setMobileOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const closer = useRef<HTMLButtonElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const { pathname } = useLocation()
  const { theme, toggleTheme } = useTheme()
  const { language, setLanguage } = useI18n()
  const activeItem = workspacePages.find(({ to }) => (
    to === '/' ? pathname === '/' : pathname === to || pathname.startsWith(`${to}/`)
  ))
  const activeLabel = tr(activeItem?.label ?? '页面不存在')

  useEffect(() => {
    document.title = `${activeLabel} · ${tr('AI 量化研究舱')}`
  }, [activeLabel, language])

  useEffect(() => {
    if (!mobileOpen) return
    closer.current?.focus()
    const dismiss = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { setMobileOpen(false); requestAnimationFrame(() => trigger.current?.focus()) }
    }
    const media = window.matchMedia('(max-width: 820px)')
    const resize = () => { if (!media.matches) setMobileOpen(false) }
    document.addEventListener('keydown', dismiss)
    media.addEventListener('change', resize)
    return () => { document.removeEventListener('keydown', dismiss); media.removeEventListener('change', resize) }
  }, [mobileOpen])

  function closeMenu(toContent = false) {
    setMobileOpen(false)
    requestAnimationFrame(() => (toContent ? content.current : trigger.current)?.focus({ preventScroll: true }))
  }

  return (
    <div className="app-shell">
      <aside id="workspace-menu" className={`sidebar ${mobileOpen ? 'mobile-open' : ''}`}>
        <div className="brand">
          <div className="brand-mark"><Activity size={22} /></div>
          <div>
            <strong>QUANT LAB</strong>
            <span>{tr("AI 量化研究舱")}</span>
          </div>
          <button ref={closer} className="mobile-close" onClick={() => closeMenu()} aria-label={tr("关闭菜单")}>
            <X size={20} />
          </button>
        </div>
        <nav aria-label={tr("研究工作台")}>
          {workspace.map(group => <div className="nav-group" key={group.label}><div className="nav-label">{tr(group.label)}</div>
          {group.items.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === '/'}
              onClick={() => { if (mobileOpen) closeMenu(true) }}
              className={({ isActive }) => (isActive ? 'active' : '')}
            >
              <Icon size={19} strokeWidth={1.8} />
              <span>{tr(label)}</span>
            </NavLink>
          ))}</div>)}
        </nav>
        <div className="sidebar-foot">
          <Settings2 size={17} />
          <div>
            <strong>{tr("研究模式")}</strong>
            <span>{tr("不连接券商 · 不真实下单")}</span>
          </div>
        </div>
      </aside>
      {mobileOpen && <button className="sidebar-scrim" tabIndex={-1} aria-label={tr("关闭菜单")} onClick={() => closeMenu()} />}
      <main className="main-area" inert={mobileOpen}>
        <header className="topbar">
          <button ref={trigger} aria-expanded={mobileOpen} aria-controls="workspace-menu" className="menu-trigger" onClick={() => setMobileOpen(true)} aria-label={tr("打开菜单")}>
            <Menu size={21} />
          </button>
          <div className="market-status"><span /><strong>{activeLabel}</strong><small>{tr("A 股研究数据")}</small></div>
          <div className="topbar-actions">
            <div className="topbar-note">{tr("数据可能延迟 · 仅供学习研究")}</div>
            <label className="language-switcher" title={tr('选择语言')}>
              <Globe2 size={16} />
              <select
                aria-label={tr('选择语言')}
                value={language}
                onChange={(event) => setLanguage(event.target.value as Language)}
              >
                {languageOptions.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
              <ChevronDown className="language-chevron" size={13} aria-hidden="true" />
            </label>
            <button className="theme-toggle" onClick={toggleTheme} aria-label={tr(theme === 'dark' ? '切换到明亮模式' : '切换到暗黑模式')} title={tr(theme === 'dark' ? '切换到明亮模式' : '切换到暗黑模式')}>
              {theme === 'dark' ? <Sun size={17} /> : <Moon size={17} />}
              <span>{tr(theme === 'dark' ? '明亮' : '暗黑')}</span>
            </button>
          </div>
        </header>
        <div ref={content} tabIndex={-1} className="content">{children}</div>
      </main>
    </div>
  )
}
