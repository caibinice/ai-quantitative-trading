import * as echarts from 'echarts/core'
import { BarChart, CandlestickChart, GaugeChart, LineChart, PieChart } from 'echarts/charts'
import {
  DataZoomComponent, GraphicComponent, GridComponent, LegendComponent, TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import EChartsReactCore from 'echarts-for-react/esm/core'
import type { EChartsReactProps } from 'echarts-for-react/esm/types'

echarts.use([
  BarChart, CandlestickChart, GaugeChart, LineChart, PieChart,
  DataZoomComponent, GraphicComponent, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer,
])

export default function Chart(props: Omit<EChartsReactProps, 'echarts'>) {
  return <EChartsReactCore {...props} echarts={echarts} />
}
