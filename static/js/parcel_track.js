// Parcel tracking: accepts trip or parcel id and shows current location
(function(){
  const wrapper = document.getElementById('parcel-track');
  if (!wrapper) return;
  const parcelId = wrapper.getAttribute('data-parcel-id'); // if you have parcel id
  const tripId = wrapper.getAttribute('data-trip-id');

  // if parcel id available, you may have endpoint to resolve trip; for now prefer tripId
  if (!tripId) return;

  const map = L.map(wrapper).setView([0,0], 13);
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{ attribution: '&copy; OSM contributors' }).addTo(map);

  let marker = null;

  function refresh() {
    fetch(`/trips/${tripId}/gps/latest`, { credentials: 'same-origin' })
      .then(r=>r.json()).then(j=>{
        const p = j.latest;
        if (!p) return;
        if (!marker) marker = L.marker([p.latitude, p.longitude]).addTo(map);
        else marker.setLatLng([p.latitude, p.longitude]);
        map.panTo([p.latitude, p.longitude]);
      }).catch(()=>{});
  }

  refresh();
  setInterval(refresh, 5000);
})();
