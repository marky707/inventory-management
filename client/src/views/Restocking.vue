<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="initializing" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="loadError && !recommendation" class="error">{{ loadError }}</div>
    <div v-else>
      <div class="card budget-card">
        <label for="restock-budget" class="budget-label">
          <span>{{ t('restocking.budgetLabel') }}</span>
          <strong class="budget-value">{{ formatMoney(budget) }}</strong>
        </label>
        <input
          id="restock-budget"
          class="budget-slider"
          type="range"
          min="0"
          :max="sliderMax"
          step="50"
          v-model.number="budget"
          :aria-valuetext="formatMoney(budget)"
          @input="scheduleLoad"
        />
        <div class="budget-scale">
          <span>{{ formatMoney(0) }}</span>
          <span>{{ formatMoney(sliderMax) }}</span>
        </div>
      </div>

      <div v-if="loadError" class="error">{{ loadError }}</div>

      <div class="stats-grid">
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.budget') }}</div>
          <div class="stat-value">{{ formatMoney(budget) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.orderTotal') }}</div>
          <div class="stat-value">{{ formatMoney(totalCost, 2) }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.remaining') }}</div>
          <div class="stat-value">{{ formatMoney(remaining, 2) }}</div>
        </div>
      </div>

      <div v-if="confirmation" class="confirmation" role="status">
        <span>{{ t('restocking.confirmation', { orderNumber: confirmation.order_number, date: formatDate(confirmation.expected_delivery) }) }}</span>
        <router-link to="/orders">{{ t('restocking.viewOrders') }}</router-link>
      </div>
      <div v-if="submitError" class="error" role="alert">{{ submitError }}</div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.recommendations') }} ({{ items.length }})</h3>
          <button
            type="button"
            class="place-order-btn"
            :disabled="!canPlaceOrder"
            @click="placeOrder"
          >
            {{ submitting ? t('restocking.placing') : t('restocking.placeOrder') }}
          </button>
        </div>

        <div v-if="items.length === 0" class="empty-state">{{ t('restocking.empty') }}</div>
        <div v-else class="table-container">
          <table>
            <thead>
              <tr>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.item') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th class="num">{{ t('restocking.table.gap') }}</th>
                <th class="num">{{ t('restocking.table.quantity') }}</th>
                <th class="num">{{ t('restocking.table.unitCost') }}</th>
                <th class="num">{{ t('restocking.table.lineTotal') }}</th>
                <th class="num">{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in items" :key="item.sku">
                <td><strong>{{ item.sku }}</strong></td>
                <td>{{ translateProductName(item.name) }}</td>
                <td>
                  <span :class="['badge', item.trend]">{{ t(`restocking.trend.${item.trend}`) }}</span>
                </td>
                <td class="num">{{ item.gap }}</td>
                <td class="num">{{ item.quantity }}</td>
                <td class="num">{{ formatMoney(item.unit_cost, 2) }}</td>
                <td class="num"><strong>{{ formatMoney(item.line_total, 2) }}</strong></td>
                <td class="num">{{ t('restocking.leadTimeDays', { count: item.lead_time_days }) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency'

const DEBOUNCE_MS = 250

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency, currentLocale, translateProductName } = useI18n()

    const initializing = ref(true)
    const loadError = ref(null)
    const recommendation = ref(null)
    const budget = ref(0)
    const sliderMax = ref(1000)

    const submitting = ref(false)
    const submitError = ref(null)
    const confirmation = ref(null)

    const items = computed(() => recommendation.value?.items ?? [])
    const totalCost = computed(() => recommendation.value?.total_cost ?? 0)
    const remaining = computed(() => recommendation.value?.remaining ?? budget.value)

    const formatMoney = (amount, decimals = 0) => {
      return decimals > 0
        ? formatCurrencyWithDecimals(amount, currentCurrency.value, decimals)
        : formatCurrency(amount, currentCurrency.value)
    }

    // Validate before formatting; fall back to the raw string for bad input
    const formatDate = (dateString) => {
      // new Date('YYYY-MM-DD') parses as UTC midnight, which displays as the
      // previous day west of UTC. Build date-only strings as local dates instead.
      const dateOnly = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateString || '')
      const date = dateOnly
        ? new Date(Number(dateOnly[1]), Number(dateOnly[2]) - 1, Number(dateOnly[3]))
        : new Date(dateString)
      if (isNaN(date.getTime())) return dateString
      return date.toLocaleDateString(currentLocale.value === 'ja' ? 'ja-JP' : 'en-US', {
        year: 'numeric',
        month: 'short',
        day: 'numeric'
      })
    }

    // Only allow ordering when the table matches the slider: while a debounced
    // refresh is pending, or after a refresh failed, the shown items are for an
    // older budget and the user would order something other than what they set.
    const canPlaceOrder = computed(() =>
      items.value.length > 0 &&
      !submitting.value &&
      !loadError.value &&
      recommendation.value?.budget === budget.value
    )

    // Each request gets an id; only the latest one may write state, so a slow
    // earlier response can't overwrite a newer slider position.
    let requestId = 0
    let debounceTimer = null

    const loadRecommendations = async () => {
      const myId = ++requestId
      const requested = budget.value
      try {
        const data = await api.getRestockRecommendations(requested)
        if (myId !== requestId) return
        recommendation.value = data
        loadError.value = null
      } catch (err) {
        if (myId !== requestId) return
        loadError.value = t('restocking.loadError')
        console.error('Restock recommendations error:', err)
      }
    }

    const scheduleLoad = () => {
      // A changed budget makes any previous confirmation/error stale
      confirmation.value = null
      submitError.value = null
      clearTimeout(debounceTimer)
      debounceTimer = setTimeout(loadRecommendations, DEBOUNCE_MS)
    }

    const init = async () => {
      try {
        // max_budget is returned regardless of budget, so budget 0 is the cheapest probe
        const probe = await api.getRestockRecommendations(0)
        const max = Number(probe.max_budget) || 0
        sliderMax.value = Math.max(1000, Math.ceil(max / 1000) * 1000)
        // Round to the slider step so the default lands on a valid value
        budget.value = Math.round(sliderMax.value / 2 / 50) * 50
        await loadRecommendations()
      } catch (err) {
        loadError.value = t('restocking.loadError')
        console.error('Restock init error:', err)
      } finally {
        initializing.value = false
      }
    }

    const placeOrder = async () => {
      if (!canPlaceOrder.value) return
      submitting.value = true
      submitError.value = null
      confirmation.value = null
      try {
        // Use the budget the shown items were computed for, not the live slider,
        // which may have moved while a debounced refresh is pending.
        confirmation.value = await api.placeRestockOrder({
          budget: recommendation.value.budget,
          items: items.value.map(({ sku, quantity }) => ({ sku, quantity }))
        })
      } catch (err) {
        submitError.value = err.response?.data?.detail || t('restocking.orderError')
        console.error('Place restock order error:', err)
      } finally {
        submitting.value = false
      }
    }

    onMounted(init)
    onBeforeUnmount(() => {
      clearTimeout(debounceTimer)
      // Invalidate any in-flight request so it can't write after unmount
      requestId++
    })

    return {
      t,
      canPlaceOrder,
      initializing,
      loadError,
      recommendation,
      budget,
      sliderMax,
      items,
      totalCost,
      remaining,
      submitting,
      submitError,
      confirmation,
      formatMoney,
      formatDate,
      scheduleLoad,
      placeOrder,
      translateProductName
    }
  }
}
</script>

<style scoped>
.budget-card {
  padding: 1.25rem 1.5rem;
  margin-bottom: 1.5rem;
}

.budget-label {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  font-size: 0.875rem;
  font-weight: 600;
  color: #64748b;
  margin-bottom: 0.75rem;
}

.budget-value {
  font-size: 1.25rem;
  color: #0f172a;
}

.budget-slider {
  width: 100%;
  accent-color: #0f172a;
}

.budget-scale {
  display: flex;
  justify-content: space-between;
  font-size: 0.75rem;
  color: #64748b;
  margin-top: 0.25rem;
}

.confirmation {
  display: flex;
  justify-content: space-between;
  gap: 1rem;
  background: #d1fae5;
  border: 1px solid #a7f3d0;
  color: #065f46;
  padding: 1rem;
  border-radius: 8px;
  margin-bottom: 1rem;
  font-size: 0.938rem;
}

.confirmation a {
  color: #065f46;
  font-weight: 600;
}

.place-order-btn {
  background: #0f172a;
  color: white;
  border: none;
  border-radius: 6px;
  padding: 0.5rem 1rem;
  font-size: 0.875rem;
  font-weight: 600;
  cursor: pointer;
}

.place-order-btn:hover:not(:disabled) {
  background: #1e293b;
}

.place-order-btn:disabled {
  background: #cbd5e1;
  cursor: not-allowed;
}

.empty-state {
  text-align: center;
  padding: 2rem;
  color: #64748b;
}

th.num,
td.num {
  text-align: right;
}
</style>
