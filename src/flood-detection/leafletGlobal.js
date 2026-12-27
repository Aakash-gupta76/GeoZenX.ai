// Leaflet-Geoman's browser bundle looks for the global `L`. Importing this module first provides it.
import L from 'leaflet';

if (typeof window !== 'undefined') window.L = window.L || L;
