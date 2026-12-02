<template>
  <section class="page" data-module="migration">
    <header class="page-head">
      <div>
        <h2>存量迁移核对</h2>
        <p class="page-desc">
          合同管理存量金额（数字或文本）迁移到整数分协议；费用管控以应付精度凭单核验金额与币种，
          接续办理升级时未核销的旧支出。上线留存原数据库内容，新版环境可凭旧凭据、原登记编号继续核销。
        </p>
      </div>
      <div class="page-actions">
        <RouterLink class="btn" to="/cost_control">前往费用管控页</RouterLink>
        <RouterLink class="btn" to="/contract">前往合同管理页</RouterLink>
      </div>
    </header>

    <MigrationConsole />
  </section>
</template>

<script setup lang="ts">
import MigrationConsole from '@/components/MigrationConsole.vue'
</script>
