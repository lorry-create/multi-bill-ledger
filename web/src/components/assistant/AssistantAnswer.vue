<script setup lang="ts">
import { computed } from "vue";
import { answerBlocks } from "../../assistant/answerBlocks";
const props = defineProps<{ text: string }>();
const blocks = computed(() => answerBlocks(props.text));
</script>

<template>
  <div class="safe-answer">
    <template v-for="(block, n) in blocks" :key="n">
      <h3 v-if="block.kind === 'heading' && block.level === 1">{{ block.text }}</h3>
      <h4 v-else-if="block.kind === 'heading'">{{ block.text }}</h4>
      <div v-else-if="block.kind === 'code'" class="answer-code">
        <small v-if="block.language">{{ block.language }}</small>
        <pre><code>{{ block.text }}</code></pre>
      </div>
      <ul v-else-if="block.kind === 'bullet'"><li v-for="(item, i) in block.items" :key="i">{{ item }}</li></ul>
      <ol v-else-if="block.kind === 'numbered'" :start="block.start"><li v-for="(item, i) in block.items" :key="i">{{ item }}</li></ol>
      <p v-else-if="block.kind === 'paragraph'">{{ block.text }}</p>
    </template>
  </div>
</template>

<style scoped>
.safe-answer{display:grid;gap:.55rem;max-width:100%;min-width:0;overflow-wrap:anywhere}
.safe-answer h3,.safe-answer h4{margin:0;font-size:1em;color:#244b3d}.safe-answer h4{font-size:.94em}
.safe-answer ul,.safe-answer ol{margin:0;padding-inline-start:1.3rem}
.safe-answer li+li{margin-top:.2rem}.safe-answer p{margin:0;white-space:pre-wrap}
.answer-code{max-width:100%;min-width:0;background:#e5efe8;border:1px solid #d9e6df;border-radius:8px;padding:7px 9px}
.answer-code small{display:block;color:#47645a;letter-spacing:.02em}.answer-code pre{max-width:100%;overflow:auto;white-space:pre;margin:0;font-size:12px}
</style>
