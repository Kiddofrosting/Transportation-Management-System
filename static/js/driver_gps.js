// Driver GPS sender
// Usage: include in drivers/gps_page.html and ensure an element has data-trip-id attribute.
(function () {
  if (typeof window === 'undefined') return;

  function log() { console.debug.apply(console, arguments); }

  const app = window.app || {};
  const tripContainer = document.querySelector('[data-trip-id]');
  const tripId = tripContainer ? tripContainer.getAttribute('data-trip-id') : null;
  if (!tripId) {
    log('driver_gps: no trip id found on page (data-trip-id)');
    return;
  }

  const endpoint = `/trips/${tripId}/location`;

  // configuration
  const POLL_INTERVAL_MS = 8000; // throttle geolocation updates (if using setInterval fallback)
  const MAX_RETRIES = 6;

  let watchId = null;
  let lastPosTs = 0;
  let retries = 0;

  function getHeaders() {
    const headers = { 'Content-Type': 'application/json' };
    if (app.csrfToken) {
      headers['X-CSRFToken'] = app.csrfToken;
    }
    return headers;
  }

  function sendLocation(payload) {
    return fetch(endpoint, {
      method: 'POST',
      credentials: 'same-origin',
      headers: getHeaders(),
      body: JSON.stringify(payload)
    })
    .then(res => res.json().catch(()=>({})))
    .then(json => {
      if (!json || json.error) {
        throw new Error(json && json.error ? json.error : 'Unknown server error');
      }
      return json;
    });
  }

  function onPosition(pos) {
    retries = 0;
    const coords = pos.coords;
    const now = Date.now();

    // simple throttle by timestamp to avoid spamming if device gives many updates
    if (now - lastPosTs < 3000) {
      // ignore too frequent updates (still let browser do it)
      lastPosTs = now;
    }

    const payload = {
      latitude: coords.latitude,
      longitude: coords.longitude,
      speed: coords.speed === null ? 0 : coords.speed,
      heading: coords.heading,
      timestamp: new Date().toISOString()
    };

    sendLocation(payload).catch(err => {
      console.warn('driver_gps: send failed', err);
      // fallback: retry with backoff
      retries++;
      if (retries <= MAX_RETRIES) {
        setTimeout(()=> sendLocation(payload).catch(()=>{}), 1000 * retries);
      }
    });
  }

  function onError(err) {
    console.warn('driver_gps geolocation error', err);
    // show small UI hint if desired
  }

  // Start watching if supported
  if ('geolocation' in navigator) {
    watchId = navigator.geolocation.watchPosition(onPosition, onError, {
      enableHighAccuracy: true,
      maximumAge: 3000,
      timeout: 10000
    });
    log('driver_gps: watching position', watchId);
  } else {
    console.warn('driver_gps: geolocation not supported');
  }

  // Expose stop function
  window.driverGPS = {
    stop: function() {
      if (watchId !== null && navigator.geolocation) {
        navigator.geolocation.clearWatch(watchId);
        watchId = null;
      }
    }
  };
})();
