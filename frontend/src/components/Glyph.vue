<script setup>
defineProps({ name: String })
const paths = {
 moon:'M20 15A9 9 0 0 1 9 4a9 9 0 1 0 11 11Z',
 sun:'M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1',
 layers:'M2 7 12 2l10 5-10 5z M2 12l10 5 10-5M2 17l10 5 10-5',
 user:'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2a5 5 0 0 1 5-5h6a5 5 0 0 1 5 5v2',
 lock:'M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3M12 14v3',
 eye:'M2 12Q12-3 22 12 12 27 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
 hidden:'M3 3l18 18M9 5q7-2 13 7l-3 4M5 8l-3 4q6 9 13 7',
 search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0ZM16 16l5 5',
 arrow:'M4 12h16m-6-6 6 6-6 6',
 shield:'M12 2 4 5v6q0 7 8 11 8-4 8-11V5zM9 12l2 2 4-5',
 grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
 team:'M3 20v-2q0-4 5-4h3q5 0 5 4v2M13 7.5a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0ZM16 4q6 3 0 7M18 14q4 1 3 6',
 org:'M9 3h6v5H9zM12 8v4H5v4m7-4h7v4M2 16h6v5H2zM16 16h6v5h-6z',
 exit:'M10 4H4v16h6M9 12h12m-5-5 5 5-5 5',
 sync:'M21 4v6h-6M3 20v-6h6M4 9a8 8 0 0 1 14-3l3 4M3 14l3 4a8 8 0 0 0 14-3',
 upload:'M3 16v5h18v-5M12 16V3M6 9l6-6 6 6',
 edit:'M14 5l5 5M4 20l5-1L21 7l-5-5L4 14z',
 book:'M12 6Q8 3 2 5v15q6-2 10 0 4-2 10 0V5q-6-2-10 1v14',
 plus:'M12 4v16M4 12h16',
 trash:'M3 6h18M6 6l1 15h10l1-15M9 6V3h6v3M10 10v7m4-7v7'
}
</script>
<template>
  <svg class="glyph" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path :d="paths[name]" /></svg>
</template>
