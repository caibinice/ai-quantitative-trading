import {
  Activity, BarChart3, BrainCircuit, CalendarCheck2, CandlestickChart,
  FlaskConical, GraduationCap, ListTodo, Newspaper, ShieldCheck, Wallet,
} from 'lucide-react'
import { lazy } from 'react'

// One catalogue drives top-level routes, navigation order and the active page title.
export const workspace = [
  { label: '从这里开始', items: [
    { to: '/', label: '研究总览', icon: BarChart3, page: lazy(() => import('./pages/Dashboard').then(m => ({ default: m.Dashboard }))) },
    { to: '/learn', label: '学习学院', icon: GraduationCap, page: lazy(() => import('./pages/LearningHome').then(m => ({ default: m.LearningHome }))) },
  ] },
  { label: '观察市场', items: [
    { to: '/market', label: '行情财务', icon: CandlestickChart, page: lazy(() => import('./pages/Market').then(m => ({ default: m.Market }))) },
    { to: '/sentiment', label: '舆情雷达', icon: Newspaper, page: lazy(() => import('./pages/Sentiment').then(m => ({ default: m.Sentiment }))) },
    { to: '/rankings', label: 'AI 选股', icon: BrainCircuit, page: lazy(() => import('./pages/Rankings').then(m => ({ default: m.Rankings }))) },
  ] },
  { label: '验证策略', items: [
    { to: '/strategy', label: '策略实验室', icon: FlaskConical, page: lazy(() => import('./pages/Strategy').then(m => ({ default: m.Strategy }))) },
    { to: '/walk-forward', label: '样本外验证', icon: CalendarCheck2, page: lazy(() => import('./pages/WalkForward').then(m => ({ default: m.WalkForward }))) },
    { to: '/practice', label: '实战研究台', icon: Activity, page: lazy(() => import('./pages/Practice').then(m => ({ default: m.Practice }))) },
    { to: '/paper', label: '纸面组合', icon: Wallet, page: lazy(() => import('./pages/Paper').then(m => ({ default: m.Paper }))) },
  ] },
  { label: '运行维护', items: [
    { to: '/data-quality', label: '数据治理', icon: ShieldCheck, page: lazy(() => import('./pages/DataQuality').then(m => ({ default: m.DataQuality }))) },
    { to: '/tasks', label: '任务中心', icon: ListTodo, page: lazy(() => import('./pages/Tasks').then(m => ({ default: m.Tasks }))) },
  ] },
]
export const workspacePages = workspace.flatMap(group => group.items)
