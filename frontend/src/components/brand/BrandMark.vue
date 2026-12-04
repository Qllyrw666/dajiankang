<script setup lang="ts">
withDefaults(
  defineProps<{
    size?: number
    /** light: 白底深字；solid: 品牌绿底白字 */
    variant?: 'solid' | 'light'
  }>(),
  { size: 34, variant: 'solid' },
)
</script>

<template>
  <span
    class="brand-mark"
    :class="variant"
    :style="{ width: `${size}px`, height: `${size}px`, fontSize: `${size * 0.5}px` }"
    aria-hidden="true"
  >
    杏
  </span>
</template>

<style scoped>
.brand-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 10px;
  font-weight: 600;
  letter-spacing: 0;
  flex: none;
  user-select: none;
}

.brand-mark.solid {
  background: linear-gradient(140deg, var(--brand-600), var(--brand-800));
  color: #fff;
  box-shadow: 0 4px 12px rgba(31, 111, 92, 0.25);
}

.brand-mark.light {
  background: rgba(255, 255, 255, 0.14);
  color: #fff;
  border: 1px solid rgba(255, 255, 255, 0.22);
}
</style>
