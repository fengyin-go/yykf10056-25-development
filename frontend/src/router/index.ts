import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import PatrolRouteView from '@/views/PatrolRouteView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/patrol', name: 'patrol-route', component: PatrolRouteView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
