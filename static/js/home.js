const smartForm = document.getElementById('smartSearchForm');
const smartInput = document.getElementById('smartQuery');
const smartResults = document.getElementById('smartResults');
const smartSuggest = document.getElementById('smartSuggest');
const nearbyButton = document.getElementById('detectLocationBtn');
const nearbyStatus = document.getElementById('nearbyStatus');
const nearbyResults = document.getElementById('nearbyResults');

let activeIntent = '';
let nearbyWatchId = null;
let lastNearbyCoords = null;
let lastNearbyUpdateAt = 0;
let nearbyRequestInFlight = false;

const TRACK_MIN_DISTANCE_METERS = 60;
const TRACK_MIN_INTERVAL_MS = 10000;

function propertyCard(p) {
  const img = p.primary_image
    ? `<div class="property-image-wrap"><img src="/uploads/${p.primary_image}" alt=""></div>`
    : `<div class="property-image-wrap bg-secondary d-flex align-items-center justify-content-center" style="height:220px"><i class="bi bi-building text-white fs-1"></i></div>`;
  return `
    <div class="col-md-6 col-lg-4">
      <div class="card property-card h-100">
        ${img}
        <div class="card-body">
          <div class="d-flex flex-wrap gap-2 mb-2">
            <span class="badge badge-type">${p.display_type || p.property_type || 'Property'}</span>
            <span class="badge badge-status ${(p.listing_intent || '').toLowerCase() === 'rent' ? 'badge-rent' : 'badge-buy'}">${(p.listing_intent || 'buy').toUpperCase()}</span>
          </div>
          <h6 class="mb-1">${p.property_name}</h6>
          <p class="text-muted small mb-1">${p.area_name || 'Surat'}</p>
          ${p.distance_km ? `<p class="small text-muted mb-1"><i class="bi bi-sign-turn-right"></i> ${p.distance_km} km away</p>` : ''}
          <p class="price mb-2">${formatINR(p.price || 0)}${p.listing_type === 'rent' ? '/mo' : ''}</p>
          <a href="/property/${p.slug}" class="btn btn-sm btn-jk-primary">View Details</a>
        </div>
      </div>
    </div>
  `;
}

function debounce(fn, wait = 300) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

async function runSmartSearch(event) {
  if (event) event.preventDefault();
  const query = (smartInput?.value || '').trim();
  if (!query) {
    smartResults.innerHTML = '';
    return;
  }

  const smartRes = await apiFetch('/api/properties/smart-search', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, limit: 12 }),
  });
  const smartData = await smartRes.json();
  if (!smartData.success) {
    smartResults.innerHTML = '<p class="text-muted">No results found.</p>';
    return;
  }

  const parsed = smartData.parsed || {};
  if (activeIntent) parsed.listing_intent = activeIntent;
  const hasStructuredFilters = Boolean(
    parsed.location || parsed.property_type || parsed.bhk || parsed.min_price || parsed.max_price || parsed.listing_intent
  );

  const params = new URLSearchParams();
  if (parsed.query && !hasStructuredFilters) params.set('q', parsed.query);
  if (parsed.location) params.set('area', parsed.location);
  if (parsed.property_type) params.set('type', parsed.property_type);
  if (parsed.bhk) params.set('bhk', parsed.bhk);
  if (parsed.min_price) params.set('min_price', parsed.min_price);
  if (parsed.max_price) params.set('max_price', parsed.max_price);
  if (parsed.listing_intent) params.set('listing_intent', parsed.listing_intent);
  params.set('limit', '9');

  const response = await fetch(`/api/properties?${params.toString()}`);
  const data = await response.json();
  if (!data.properties?.length) {
    smartResults.innerHTML = '<p class="text-muted mt-3">No properties match this search.</p>';
    return;
  }
  smartResults.innerHTML = data.properties.map((p) => propertyCard(p)).join('');
}

async function loadSuggest() {
  const query = (smartInput?.value || '').trim();
  if (query.length < 2) {
    smartSuggest.innerHTML = '';
    return;
  }
  const response = await fetch(`/api/properties/suggest?q=${encodeURIComponent(query)}`);
  const data = await response.json();
  if (!data.properties?.length) {
    smartSuggest.innerHTML = '';
    return;
  }
  smartSuggest.innerHTML = data.properties
    .map((p) => `<button type="button" class="suggest-item" data-query="${p.property_name}">${p.property_name} <small>${p.area_name}</small></button>`)
    .join('');
  smartSuggest.querySelectorAll('.suggest-item').forEach((btn) => {
    btn.addEventListener('click', () => {
      smartInput.value = btn.dataset.query;
      smartSuggest.innerHTML = '';
      runSmartSearch();
    });
  });
}

async function loadNearbyProperties(lat, lng) {
  const response = await fetch(`/api/properties/nearby?lat=${lat}&lng=${lng}&radius_km=12&limit=9`);
  const data = await response.json();
  if (!data.success) {
    nearbyStatus.textContent = data.error || 'Unable to load nearby properties.';
    return;
  }
  if (!data.properties?.length) {
    nearbyStatus.textContent = 'No nearby properties found within 12 km.';
    nearbyResults.innerHTML = '';
    return;
  }
  nearbyStatus.textContent = `Showing ${data.properties.length} nearby property(s).`;
  nearbyResults.innerHTML = data.properties.map((p) => propertyCard(p)).join('');
}

function distanceMeters(lat1, lng1, lat2, lng2) {
  const toRad = (value) => (value * Math.PI) / 180;
  const earthRadius = 6371000;
  const dLat = toRad(lat2 - lat1);
  const dLng = toRad(lng2 - lng1);
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) *
      Math.sin(dLng / 2) * Math.sin(dLng / 2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  return earthRadius * c;
}

async function trackNearby(lat, lng, { force = false } = {}) {
  const now = Date.now();
  if (!force && lastNearbyCoords) {
    const movedMeters = distanceMeters(
      lastNearbyCoords.lat,
      lastNearbyCoords.lng,
      lat,
      lng
    );
    const recentUpdate = now - lastNearbyUpdateAt < TRACK_MIN_INTERVAL_MS;
    if (movedMeters < TRACK_MIN_DISTANCE_METERS && recentUpdate) {
      return;
    }
  }

  lastNearbyCoords = { lat, lng };
  lastNearbyUpdateAt = now;

  if (nearbyRequestInFlight) return;
  nearbyRequestInFlight = true;
  nearbyStatus.textContent = 'Tracking location and updating nearby properties...';
  try {
    await loadNearbyProperties(lat, lng);
  } finally {
    nearbyRequestInFlight = false;
  }
}

function stopLocationTracking() {
  if (nearbyWatchId !== null && navigator.geolocation) {
    navigator.geolocation.clearWatch(nearbyWatchId);
  }
  nearbyWatchId = null;
  if (nearbyButton) {
    nearbyButton.innerHTML = '<i class="bi bi-geo-alt"></i> Allow Location';
    nearbyButton.classList.remove('btn-success');
    nearbyButton.classList.add('btn-jk-outline');
  }
}

function startLocationTracking({ silent = false } = {}) {
  if (!navigator.geolocation) {
    nearbyStatus.textContent = 'Geolocation is not supported in this browser.';
    return;
  }
  if (nearbyWatchId !== null) {
    nearbyStatus.textContent = 'Live GPS tracking is already active.';
    return;
  }

  if (!silent) nearbyStatus.textContent = 'Requesting location permission...';
  nearbyWatchId = navigator.geolocation.watchPosition(
    (position) => {
      const lat = position.coords.latitude;
      const lng = position.coords.longitude;
      if (nearbyButton) {
        nearbyButton.innerHTML = '<i class="bi bi-geo-fill"></i> GPS Tracking On';
        nearbyButton.classList.remove('btn-jk-outline');
        nearbyButton.classList.add('btn-success');
      }
      trackNearby(lat, lng, { force: !lastNearbyCoords });
    },
    (error) => {
      if (error?.code === 1) {
        nearbyStatus.textContent = 'Location access denied. Allow location to see nearby properties.';
      } else if (error?.code === 2) {
        nearbyStatus.textContent = 'Unable to detect your location. Please check GPS settings.';
      } else {
        nearbyStatus.textContent = 'Location request timed out. Please try again.';
      }
      stopLocationTracking();
    },
    { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 }
  );
}

async function autoStartTrackingIfGranted() {
  if (!navigator.permissions || !navigator.geolocation) return;
  try {
    const permission = await navigator.permissions.query({ name: 'geolocation' });
    if (permission.state === 'granted') {
      startLocationTracking({ silent: true });
    }
  } catch (_error) {
    // Ignore browsers that do not support geolocation permission query.
  }
}

document.querySelectorAll('.intent-tab').forEach((tab) => {
  tab.addEventListener('click', () => {
    document.querySelectorAll('.intent-tab').forEach((item) => item.classList.remove('active'));
    tab.classList.add('active');
    activeIntent = tab.dataset.intent || '';
    if ((smartInput?.value || '').trim()) runSmartSearch();
  });
});

smartForm?.addEventListener('submit', runSmartSearch);
smartInput?.addEventListener('input', debounce(loadSuggest, 250));
nearbyButton?.addEventListener('click', () => startLocationTracking());
autoStartTrackingIfGranted();

document.querySelectorAll('.popular-search-chip').forEach((chip) => {
  chip.addEventListener('click', () => {
    const query = chip.dataset.query || chip.textContent.trim();
    if (!smartInput) return;
    smartInput.value = query;
    smartSuggest.innerHTML = '';
    runSmartSearch();
  });
});
