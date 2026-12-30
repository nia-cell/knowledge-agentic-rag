import { createApp } from 'vue'
import App from './Session.vue'
import Glyph from './components/Glyph.vue'
import './styles.css'
import './workspace.css'

createApp(App).component('Glyph', Glyph).mount('#app')
import './studio.css'
