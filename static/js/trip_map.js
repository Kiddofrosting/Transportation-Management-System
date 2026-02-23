// Trip live map for admin/manager viewing one trip
(function(){
  const mapEl = document.getElementById('trip-map');
  if (!mapEl) return;

  const tripId = mapEl.getAttribute('data-trip-id');
  if (!tripId) return;

  const latestUrl = `/trips/${tripId}/gps/latest`;
  const historyUrl = `/trips/${tripId}/gps/history?minutes=60`;

  const map = L.map(mapEl).setView([0,0], 13);
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{ attribution: '&copy; OSM contributors' }).addTo(map);

  let marker = null;
  let polyline = null;

  function setMarker(lat, lon, meta) {
    if (!marker) {
      marker = L.marker([lat, lon]).addTo(map);
    } else {
      marker.setLatLng([lat, lon]);
    }
    if (meta && meta.popup) marker.bindPopup(meta.popup);
    map.panTo([lat, lon], {animate: true});
  }

  function loadLatest() {
    fetch(latestUrl, { credentials: 'same-origin' })
      .then(r=>r.json())
      .then(j=>{
        if (!j.latest) return;
        const p = j.latest;
        setMarker(p.latitude, p.longitude, { popup: `Speed: ${p.speed || 0} @ ${p.timestamp || ''}`});
      }).catch(()=>{});
  }

  function loadHistory() {
    fetch(historyUrl, { credentials: 'same-origin' })
      .then(r=>r.json()).then(j=>{
        const pts = (j.history || []).map(p => [p.latitude, p.longitude]);
        if (pts.length) {
          if (polyline) polyline.setLatLngs(pts);
          else polyline = L.polyline(pts, {weight: 4}).addTo(map);
          map.fitBounds(polyline.getBounds(), {maxZoom: 16});
        }
      }).catch(()=>{});
  }

  loadHistory(); // draw last hour route once
  loadLatest(); // position marker immediately

  // Poll latest point
  setInterval(loadLatest, 3000); // 3s
})();
