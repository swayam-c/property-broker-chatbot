(function () {
  const form = document.getElementById('sellPropertyForm');
  const typeSelect = document.getElementById('propertyTypeSelect');
  const unitWrap = document.getElementById('unitNumberWrap');
  const unitLabel = document.getElementById('unitNumberLabel');
  const unitInput = document.getElementById('unitNumberInput');
  const apartmentWrap = document.getElementById('apartmentNumberWrap');
  const flatWrap = document.getElementById('flatNumberWrap');
  const locationInput = document.getElementById('sellLocationInput');
  const cityInput = document.getElementById('sellCityInput');
  const areaInput = document.getElementById('areaInput');
  const bhkInput = document.getElementById('bhkInput');
  const aiPanel = document.getElementById('aiPricePanel');
  const aiLoading = document.getElementById('aiPriceLoading');
  const aiError = document.getElementById('aiPriceError');
  const expectedWrap = document.getElementById('expectedPriceWrap');
  const expectedInput = document.getElementById('expectedPriceInput');
  const submitBtn = document.getElementById('sellSubmitBtn');
  const useAiBtn = document.getElementById('useAiPriceBtn');

  if (!form || !typeSelect) return;

  const unitLabels = {
    residential: 'Flat Number',
    villa: 'Villa Number',
    bungalow: 'Bungalow Number',
    plot: 'Plot Number',
    commercial: 'Shop / Office Number',
  };

  let latestPrediction = null;
  let predictTimer = null;

  function formatINR(value) {
    const num = Number(value || 0);
    return `₹${num.toLocaleString('en-IN')}`;
  }

  function syncUnitFields() {
    if (!unitWrap || !unitInput) return;
    const type = (typeSelect.value || '').toLowerCase();
    const isApartment = type === 'apartment';

    apartmentWrap?.classList.toggle('d-none', !isApartment);
    flatWrap?.classList.toggle('d-none', !isApartment);
    unitWrap.classList.toggle('d-none', isApartment);

    if (isApartment) {
      unitInput.removeAttribute('name');
      unitInput.disabled = true;
    } else {
      unitInput.setAttribute('name', 'bungalow_number');
      unitInput.disabled = false;
      const text = unitLabels[type] || 'Unit Number';
      if (unitLabel) unitLabel.textContent = text;
      unitInput.placeholder = text;
    }
  }

  function canPredict() {
    return Boolean(
      (locationInput?.value || '').trim() &&
      (typeSelect.value || '').trim() &&
      Number(areaInput?.value) > 0
    );
  }

  function setPredictionUI(state) {
    aiLoading?.classList.toggle('d-none', state !== 'loading');
    aiPanel?.classList.toggle('d-none', state !== 'ready');
    aiError?.classList.toggle('d-none', state !== 'error');
    if (state !== 'ready') {
      expectedWrap?.classList.add('d-none');
      expectedInput?.removeAttribute('required');
      submitBtn.disabled = true;
    }
  }

  function renderPrediction(data) {
    latestPrediction = data;
    document.getElementById('aiPriceLocality').textContent = `${data.locality}, ${data.city || 'Surat'}`;
    document.getElementById('aiPriceValue').textContent = formatINR(data.estimated_value || data.predicted_price_inr);
    document.getElementById('aiPriceRange').textContent =
      `Typical range: ${formatINR(data.price_range_low)} – ${formatINR(data.price_range_high)}`;
    document.getElementById('aiPricePerSqft').textContent = formatINR(data.per_sqft || data.locality_rate_per_sqft_inr);
    document.getElementById('aiPriceArea').textContent = `${Number(data.area_sqft).toLocaleString('en-IN')} sq.ft`;
    document.getElementById('aiPriceType').textContent = data.property_type || '—';

    const bar = document.getElementById('aiPriceBarFill');
    if (bar) {
      const pct = Math.min(100, Math.max(18, Math.log10((data.estimated_value || 1) / 100000) * 22));
      bar.style.width = `${pct}%`;
    }

    setPredictionUI('ready');
    expectedWrap?.classList.remove('d-none');
    expectedInput?.setAttribute('required', 'required');
    if (!expectedInput.value) {
      expectedInput.value = Math.round(data.estimated_value || data.predicted_price_inr || 0);
    }
    submitBtn.disabled = false;
  }

  async function runPrediction() {
    if (!canPredict()) {
      setPredictionUI('idle');
      aiPanel?.classList.add('d-none');
      aiError?.classList.add('d-none');
      expectedWrap?.classList.add('d-none');
      expectedInput?.removeAttribute('required');
      submitBtn.disabled = true;
      return;
    }

    setPredictionUI('loading');
    aiError?.classList.add('d-none');

    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
    try {
      const res = await fetch('/api/predict-price', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': csrf,
        },
        body: JSON.stringify({
          city: cityInput?.value || 'Surat',
          location_area: locationInput.value.trim(),
          area_name: locationInput.value.trim(),
          property_type: typeSelect.value,
          sq_ft: Number(areaInput.value),
          bhk: Number(bhkInput?.value || 0),
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.success) {
        throw new Error(data.error || 'Prediction failed');
      }
      renderPrediction(data);
    } catch (err) {
      setPredictionUI('error');
      aiError.textContent = err.message || 'Unable to predict price for this location.';
      aiError.classList.remove('d-none');
    }
  }

  function schedulePrediction() {
    clearTimeout(predictTimer);
    predictTimer = setTimeout(runPrediction, 450);
  }

  typeSelect.addEventListener('change', () => {
    syncUnitFields();
    schedulePrediction();
  });

  [locationInput, areaInput, bhkInput, cityInput].forEach((el) => {
    el?.addEventListener('input', schedulePrediction);
    el?.addEventListener('change', schedulePrediction);
  });

  useAiBtn?.addEventListener('click', () => {
    if (!latestPrediction) return;
    expectedInput.value = Math.round(latestPrediction.estimated_value || latestPrediction.predicted_price_inr || 0);
    expectedInput.focus();
  });

  form.addEventListener('submit', (e) => {
    if (!expectedInput?.value || Number(expectedInput.value) <= 0) {
      e.preventDefault();
      expectedWrap?.classList.remove('d-none');
      expectedInput?.setAttribute('required', 'required');
      expectedInput?.focus();
      alert('Please enter your expected price after reviewing the AI estimate.');
    }
  });

  syncUnitFields();
  setPredictionUI('idle');
})();
