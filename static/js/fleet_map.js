// Fleet map: shows aggregated latest points for active trips
(function(){
  const mapEl = document.getElementById('fleet-map');
  if (!mapEl) return;

  const apiUrl = '/trips/map/fleet?minutes=15';
  const map = L.map(mapEl).setView([0,0], 6);
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{ attribution: '&copy; OSM contributors' }).addTo(map);

  let markers = {};

  function refresh() {
    fetch(apiUrl, { credentials: 'same-origin' })
      .then(r=>r.json()).then(j=>{
        const list = j.fleet || [];
        const seen = new Set();
        list.forEach(item=>{
          const id = item.trip_id;
          seen.add(id);
          const lat = item.lat;
          const lon = item.lon;
          if (!lat || !lon) return;
          if (!markers[id]) {
            markers[id] = L.marker([lat, lon]).addTo(map).bindPopup(`${item.trip_code || id}`);
          } else {
            markers[id].setLatLng([lat, lon]);
          }
        });
        // remove obsolete markers
        Object.keys(markers).forEach(k => { if (!seen.has(k)){ map.removeLayer(markers[k]); delete markers[k]; }});
      }).catch(()=>{});
  }

  refresh();
  setInterval(refresh, 5000); // 5s
})();
