<template>
  <svg class="hero" aria-hidden="true" viewBox="0 0 440 158" fill="none">
    <defs>
      <linearGradient id="cap" x1="0" y1=".1" x2=".8" y2=".9">
        <stop stop-color="#b99dff" />
        <stop offset=".5" stop-color="#8861fa" />
        <stop offset="1" stop-color="#6337ee" />
      </linearGradient>
      <linearGradient id="edge">
        <stop stop-color="#7547fa" />
        <stop offset=".48" stop-color="#9e79ff" />
        <stop offset=".55" stop-color="#7340ed" />
        <stop offset="1" stop-color="#5320d9" />
      </linearGradient>
      <linearGradient id="glass">
        <stop stop-color="#ddd4ff" />
        <stop offset=".45" stop-color="#f5f1ff" />
        <stop offset=".6" stop-color="#d9cbff" />
        <stop offset="1" stop-color="#b59dff" />
      </linearGradient>
      <linearGradient id="shine" x2=".4" y2="1">
        <stop stop-color="#fff" stop-opacity=".78" />
        <stop offset=".55" stop-color="#fff" stop-opacity=".08" />
      </linearGradient>
      <radialGradient id="fade">
        <stop stop-color="white" />
        <stop offset="1" />
      </radialGradient>
      <mask id="grid"><ellipse cx="220" cy="88" rx="220" ry="86" fill="url(#fade)" /></mask>
      <filter id="blur" x="-1" y="-1" width="3" height="3">
        <feGaussianBlur stdDeviation="7" />
      </filter>
      <path
        id="tile"
        d="M161 53Q151 47 162 41L208 17Q220 11 232 17L278 41Q289 47 279 53L232 78Q220 84 208 78Z"
      />
      <path
        id="depth"
        d="M156.7 47V57Q157 61 163 65L208 89Q220 95 232 89L277 65Q283 62 283.3 57V47Z"
      />
      <path id="star" d="M0-10Q1-1 9 0Q1 1 0 10Q-1 1-9 0Q-1-1 0-10" />
    </defs>
    <g mask="url(#grid)" stroke="#c5afff" stroke-width=".9">
      <g v-for="i in 11" :key="i" :transform="'translate(' + (i - 6) * 48 + ' 0)'">
        <path d="M0 -15L440 205M0 205L440 -15" />
      </g>
    </g>
    <ellipse cx="220" cy="118" rx="53" ry="16" fill="#8252fa" opacity=".25" filter="url(#blur)" />
    <g v-for="y in [50, 27]" :key="y" :transform="'translate(0 ' + y + ')'">
      <use href="#depth" fill="url(#glass)" stroke="#c1aaff" />
      <use href="#tile" fill="#ebe5ff" stroke="#fff" stroke-width="1.8" />
      <use href="#tile" fill="url(#shine)" stroke="#b59aff" stroke-width=".65" />
      <ellipse cx="220" cy="45" rx="47" ry="20" filter="url(#blur)" fill="#8153f8" opacity=".32" />
    </g>
    <use href="#depth" fill="url(#edge)" stroke="#7142f3" />
    <use href="#tile" fill="url(#cap)" stroke="#9772fc" />
    <use href="#tile" fill="url(#shine)" stroke="#fff" stroke-width="1.4" opacity=".48" />
    <path
      d="M202 36L220 46L202 56M222 57L239 48"
      stroke="#fff"
      stroke-width="6"
      stroke-linecap="round"
      stroke-linejoin="round"
    />
    <g fill="#976cff">
      <use href="#star" transform="translate(131 49) scale(.9)" />
      <use href="#star" transform="translate(308 72) scale(.68)" />
      <use href="#star" transform="translate(284 20) scale(.52)" />
      <circle cx="151" cy="102" r="2.4" />
      <circle cx="327" cy="50" r="2" opacity=".6" />
      <circle cx="108" cy="81" r="1.8" opacity=".6" />
    </g>
  </svg>
</template>
