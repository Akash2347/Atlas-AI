# Live restoration evidence

These are real authenticated API calls. Expected answers come from independent fixture calculations. A verified query is counted as failed when its answer differs. Earlier failed attempts remain in validation logs; rows below use each harness's most recently saved result. Measurements from different development revisions are not a controlled latency benchmark.

**37/37 applicable scenarios have historical passing live evidence.** Correct clarifications count as passes. A pass on one source does not establish support on every backend. Results span development revisions.

**MSSQL/Excel-only rollout: 37/37 applicable scenario IDs have fresh supported-source evidence:** 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 33, 34, 35, 36, 37, 38, 40. This includes correct clarifications and Excel pagination/export (scenario 40); historical MySQL/CSV/SQLite runs do not count toward this rollout.

**37 applicable tests; 3 explicitly skipped.** Earlier evidence for skipped cases is preserved in the raw reports and excluded from the active totals.

| Skipped test | Scenario | Status |
|---|---|---|
| 31 | Repeat representative questions using different table and column names | SKIPPED — User requested |
| 32 | Repeat representative questions against a different relational schema | SKIPPED — User requested |
| 39 | Test questions involving missing values | SKIPPED — User requested |

| Case | Question | Source | Selected tables | Planning | SQL generation | Validation | Execution | Answer correctness | Seconds | Result |
|---|---|---|---|---|---|---|---|---|---:|---|
| 1 | Show me the first 10 records from the restaurant sales data. | mssql | RestaurantSales | records | omnisql | VERIFIED | Executed | Correct | 24.238 | PASS |
| 1 | Show me the first 10 records from the restaurant sales data. | mysql | restaurantsales | records | omnisql | VERIFIED | Executed | Correct | 0.147 | PASS |
| 1 | Show me the first 10 records from the restaurant sales data. | sqlite | RestaurantSales | records | deterministic_fallback | VERIFIED | Executed | Correct | 707.711 | PASS |
| 2 | How many total records are in the database? | mssql | — | scope_clarification | Not reached | UNRESOLVED | Not executed (clarification) | Correct clarification | 0.143 | PASS |
| 2 | How many total records are in the database? | mysql | — | scope_clarification | Not reached | UNRESOLVED | Not executed (clarification) | Correct clarification | 0.035 | PASS |
| 2 | How many total records are in the database? | sqlite | — | scope_clarification | Not reached | UNRESOLVED | Not executed (clarification) | Correct clarification | 0.046 | PASS |
| 3 | Show all available restaurant locations. | mssql | Restaurants | distinct_values | omnisql | VERIFIED | Executed | Correct | 16.713 | PASS |
| 3 | Show all available restaurant locations. | mysql | restaurants | distinct_values | omnisql | VERIFIED | Executed | Correct | 15.754 | PASS |
| 3 | Show all available restaurant locations. | sqlite | Restaurants | distinct_values | omnisql | VERIFIED | Executed | Correct | 31.144 | PASS |
| 4 | What is the average customer rating? | mssql | CustomerReviews | model | deterministic_fallback | VERIFIED | Executed | Correct | 160.136 | PASS |
| 4 | What is the average customer rating? | sqlite | CustomerReviews | model | omnisql | VERIFIED | Executed | Correct | 268.107 | PASS |
| 5 | Show the total number of restaurants in each city. | mssql | Restaurants | model | omnisql | VERIFIED | Executed | Correct | 283.299 | PASS |
| 5 | Show the total number of restaurants in each city. | sqlite | Restaurants | model | omnisql | VERIFIED | Executed | Correct | 445.242 | PASS |
| 6 | Give me the top 10 restaurant locations based on customer rating. | mssql | CustomerReviews, Restaurants | model | omnisql | VERIFIED | Executed | Correct | 290.201 | PASS |
| 6 | Give me the top 10 restaurant locations based on customer rating. | sqlite | CustomerReviews, Restaurants | model | omnisql | VERIFIED | Executed | Correct | 243.979 | PASS |
| 7 | Show the 10 highest-rated restaurants. | mssql | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 299.495 | PASS |
| 7 | Show the 10 highest-rated restaurants. | sqlite | CustomerReviews, Restaurants | model | omnisql | VERIFIED | Executed | Correct | 280.020 | PASS |
| 8 | Which city has the highest average restaurant rating? | mssql | CustomerReviews, Restaurants | model | omnisql | VERIFIED | Executed | Correct | 295.593 | PASS |
| 8 | Which city has the highest average restaurant rating? | sqlite | CustomerReviews, Restaurants | model | omnisql | VERIFIED | Executed | Correct | 265.665 | PASS |
| 9 | Show the top 5 restaurants by total sales. | mssql | RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 333.609 | PASS |
| 9 | Show the top 5 restaurants by total sales. | sqlite | RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 287.557 | PASS |
| 10 | Which restaurant has the most customer reviews? | mssql | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 298.133 | PASS |
| 10 | Which restaurant has the most customer reviews? | sqlite | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 271.798 | PASS |
| 11 | Show restaurants with customer ratings above 4. | mssql | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 253.953 | PASS |
| 11 | Show restaurants with customer ratings above 4. | sqlite | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 257.317 | PASS |
| 12 | Find restaurants in Cedar with ratings above 4.5. | mssql | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 252.573 | PASS |
| 12 | Find restaurants in Cedar with ratings above 4.5. | sqlite | CustomerReviews, Restaurants | model | Not reached | INVALID | Not executed | Failed / no correct answer | 819.485 | FAIL |
| 13 | Show restaurants with more than 100 customer reviews. | mssql | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 269.017 | PASS |
| 13 | Show restaurants with more than 100 customer reviews. | sqlite | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 496.593 | PASS |
| 14 | Find restaurants whose total sales exceed the overall average restaurant total sales. | mssql | RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 436.359 | PASS |
| 14 | Find restaurants whose total sales exceed the overall average restaurant total sales. | sqlite | RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 375.289 | PASS |
| 15 | Calculate total sales for each restaurant. | mssql | RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 212.261 | PASS |
| 15 | Calculate total sales for each restaurant. | sqlite | RestaurantSales, Restaurants | model | Not reached | INVALID | Not executed | Failed / no correct answer | 542.037 | FAIL |
| 16 | Show average customer rating by city. | mssql | CustomerReviews, Restaurants | model | omnisql | VERIFIED | Executed | Correct | 307.133 | PASS |
| 16 | Show average customer rating by city. | sqlite | CustomerReviews, Restaurants | model | omnisql | VERIFIED | Executed | Correct | 208.927 | PASS |
| 17 | Count restaurants by location. | mssql | Restaurants | explicit_relational | omnisql | VERIFIED | Executed | Correct | 39.677 | PASS |
| 17 | Count restaurants by location. | sqlite | Restaurants | model | omnisql | VERIFIED | Executed | Correct | 278.669 | PASS |
| 18 | Show monthly restaurant sales totals. | mssql | RestaurantSales | model | deterministic_fallback | VERIFIED | Executed | Correct | 196.483 | PASS |
| 18 | Show monthly restaurant sales totals. | sqlite | RestaurantSales | model | Not reached | UNRESOLVED | Not executed | Failed / no correct answer | 5154.247 | FAIL |
| 19 | Compare average ratings across locations. | mssql | CustomerReviews, Restaurants | model | omnisql | VERIFIED | Executed | Correct | 270.572 | PASS |
| 19 | Compare average ratings across locations. | sqlite | CustomerReviews, Restaurants | model | omnisql | VERIFIED | Executed | Correct | 238.663 | PASS |
| 20 | Show restaurant names, locations, customer ratings, and total sales. | mssql | CustomerReviews, RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 554.835 | PASS |
| 20 | Show restaurant names, locations, customer ratings, and total sales. | sqlite | CustomerReviews, RestaurantSales, Restaurants | model | Not reached | INVALID | Not executed | Failed / no correct answer | 1017.212 | FAIL |
| 21 | Find the top 10 restaurants based on customer ratings and total revenue. | mssql | — | ranking_policy_clarification | Not reached | UNRESOLVED | Not executed (clarification) | Correct clarification | 0.050 | PASS |
| 21 | Find the top 10 restaurants based on customer ratings and total revenue. | sqlite | — | ranking_policy_clarification | Not reached | UNRESOLVED | Not executed (clarification) | Correct clarification | 8.389 | PASS |
| 22 | Compare restaurant sales with their customer ratings. | mssql | CustomerReviews, RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 281.191 | PASS |
| 22 | Compare restaurant sales with their customer ratings. | sqlite | CustomerReviews, RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Failed / no correct answer | 525.542 | FAIL |
| 23 | Find restaurants that have customer reviews but no recorded sales. | mssql | CustomerReviews, RestaurantSales, Restaurants | presence_absence | deterministic_fallback | VERIFIED | Executed | Correct | 96.056 | PASS |
| 23 | Find restaurants that have customer reviews but no recorded sales. | sqlite | CustomerReviews, RestaurantSales | model | Not reached | INVALID | Not executed | Failed / no correct answer | 1296.134 | FAIL |
| 24 | Show the highest-rated restaurant in each city. | mssql | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 368.478 | PASS |
| 24 | Show the highest-rated restaurant in each city. | sqlite | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Failed / no correct answer | 746.092 | FAIL |
| 25 | Identify restaurants whose sales increased compared with the previous month. | mssql | RestaurantSales, Restaurants | bound_calendar_comparison | deterministic_fallback | VERIFIED | Executed | Correct | 288.848 | PASS |
| 25 | Identify restaurants whose sales increased compared with the previous month. | sqlite | RestaurantSales, Restaurants | model | Not reached | INVALID | Not executed | Failed / no correct answer | 1162.134 | FAIL |
| 26 | Which restaurant locations have above-average ratings but below-average sales? | mssql | CustomerReviews, RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 305.181 | PASS |
| 26 | Which restaurant locations have above-average ratings but below-average sales? | sqlite | CustomerReviews, RestaurantSales, Restaurants | model | Not reached | INVALID | Not executed | Failed / no correct answer | 421.410 | FAIL |
| 27 | Find the top 10 restaurants by revenue within each city. | mssql | RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 330.305 | PASS |
| 27 | Find the top 10 restaurants by revenue within each city. | sqlite | RestaurantSales, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 348.489 | PASS |
| 28 | Compare this month's restaurant revenue with the previous month's revenue. | mssql | RestaurantSales | model | deterministic_fallback | VERIFIED | Executed | Correct | 407.034 | PASS |
| 28 | Compare this month's restaurant revenue with the previous month's revenue. | sqlite | RestaurantSales | model | Not reached | INVALID | Not executed | Failed / no correct answer | 853.573 | FAIL |
| 29 | Identify restaurants with declining customer ratings over time. | mssql | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Correct | 376.293 | PASS |
| 29 | Identify restaurants with declining customer ratings over time. | sqlite | CustomerReviews, Restaurants | model | deterministic_fallback | VERIFIED | Executed | Failed / no correct answer | 476.253 | FAIL |
| 30 | Rank restaurant locations using average customer rating and total review count. | mssql | — | ranking_policy_clarification | Not reached | UNRESOLVED | Not executed (clarification) | Correct clarification | 0.046 | PASS |
| 30 | Rank restaurant locations using average customer rating and total review count. | sqlite | — | ranking_policy_clarification | Not reached | UNRESOLVED | Not executed (clarification) | Correct clarification | 0.157 | PASS |
| 33 | Display all entries in flux readouts | CSV | FluxReadouts_1cced744.csv::CSV | records | Dataframe | VERIFIED | Executed | Correct | 0.063 | PASS |
| 33 | Display all entries in flux readouts | Excel (.xlsx) | FluxReadouts_69385152.xlsx::Readings | records | Not reached | VERIFIED | Executed | Correct | 0.093 | PASS |
| 34 | Show first 4 records from Measurements | MSSQL | Measurements | records | omnisql | VERIFIED | Executed | Correct | 20.154 | PASS |
| 34 | Show first 4 records from Measurements | SQLite | Measurements | records | omnisql | VERIFIED | Executed | Correct | 37.993 | PASS |
| 35 | Show first 4 records from FluxReadouts | CSV | FluxReadouts_1cced744.csv::CSV | records | Dataframe | VERIFIED | Executed | Correct | 0.068 | PASS |
| 35 | Show first 4 records from FluxReadouts | Excel (.xlsx) | FluxReadouts_69385152.xlsx::Readings | records | Not reached | VERIFIED | Executed | Correct | 0.091 | PASS |
| 36 | Show first 1 records from Duplicated | CSV | — | scope_clarification | Dataframe | UNRESOLVED | Not executed (clarification) | Correct clarification | 0.396 | PASS |
| 36 | Show first 1 records from Duplicated | Excel (.xlsx) | — | scope_clarification | Not reached | UNRESOLVED | Not executed (clarification) | Correct clarification | 0.490 | PASS |
| 37 | Show labels from Segments alongside amounts from UnrelatedValues | MSSQL | — | model | Not reached | UNRESOLVED | Not executed (clarification) | Correct clarification | 147.492 | PASS |
| 37 | Show labels from Segments alongside amounts from UnrelatedValues | SQLite | — | model | Not reached | UNRESOLVED | Not executed (clarification) | Correct clarification | 260.162 | PASS |
| 38 | Calculate sum of Magnitude from FluxReadouts; count rows in FluxReadouts | CSV | FluxReadouts_1e9f479c.csv::CSV | model | Dataframe | VERIFIED | Executed | Correct | 120.126 | PASS |
| 38 | Calculate sum of Magnitude from FluxReadouts; count rows in FluxReadouts | Excel (.xlsx) | FluxReadouts_08c3b60b.xlsx::Readings | model | Not reached | VERIFIED | Executed | Correct | 122.452 | PASS |
| 40 | Show all records from RestaurantSales. | mssql | RestaurantSales | explicit_relational | omnisql | VERIFIED | Executed | Correct | 17.153 | PASS |
| 40 | Show all records from RestaurantSales. | mysql | restaurantsales | explicit_relational | omnisql | VERIFIED | Executed | Correct | 22.031 | PASS |
| 40 | Show all records from RestaurantSales. | sqlite | RestaurantSales | explicit_relational | omnisql | VERIFIED | Executed | Correct | 20.254 | PASS |

## Stage timings and model calls

Times below are seconds. Queue time is separated from model wall time; SDK durations are converted from nanoseconds. No result rows are cached: reuse refers to plans and compilation artifacts.

| Case/source | Qwen calls | SQL calls | Cache hits | Loading | Prompt evaluation | Token generation | Model wall | Model queue | SQL/dataframe execution | HTTP + oracle/pages |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 / mssql | 0 | 1 | 0 | 0.004 | 9.891 | 12.640 | 23.031 | 0.000 | 1.107 | 24.238 |
| 1 / mysql | 0 | 0 | 2 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.056 | 0.147 |
| 1 / sqlite | 0 | 2 | 0 | 0.011 | 12.158 | 31.256 | 44.156 | 52.545 | 0.056 | 707.711 |
| 2 / mssql | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.000 | 0.143 |
| 2 / mysql | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.000 | 0.035 |
| 2 / sqlite | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.000 | 0.046 |
| 3 / mssql | 0 | 1 | 0 | 0.004 | 5.444 | 7.836 | 13.766 | 0.000 | 1.149 | 16.713 |
| 3 / mysql | 0 | 1 | 0 | 0.005 | 4.402 | 10.894 | 15.562 | 0.000 | 0.057 | 15.754 |
| 3 / sqlite | 0 | 1 | 0 | 0.005 | 5.216 | 9.662 | 15.171 | 15.774 | 0.055 | 31.144 |
| 4 / mssql | 1 | 2 | 0 | 27.212 | 27.244 | 103.548 | 158.749 | 0.000 | 1.219 | 160.136 |
| 4 / sqlite | 1 | 1 | 0 | 0.011 | 12.607 | 82.115 | 95.516 | 172.377 | 0.047 | 268.107 |
| 5 / mssql | 2 | 1 | 0 | 29.810 | 30.208 | 220.191 | 281.140 | 0.000 | 1.451 | 283.299 |
| 5 / sqlite | 2 | 1 | 0 | 31.075 | 29.462 | 222.838 | 284.422 | 160.499 | 0.070 | 445.242 |
| 6 / mssql | 1 | 1 | 0 | 27.138 | 33.879 | 225.298 | 286.829 | 0.000 | 1.379 | 290.201 |
| 6 / sqlite | 1 | 1 | 0 | 14.271 | 22.234 | 206.374 | 243.407 | 0.000 | 0.043 | 243.979 |
| 7 / mssql | 1 | 2 | 0 | 22.509 | 45.381 | 227.011 | 295.719 | 0.000 | 1.401 | 299.495 |
| 7 / sqlite | 1 | 1 | 0 | 31.239 | 33.165 | 214.660 | 279.640 | 0.000 | 0.071 | 280.020 |
| 8 / mssql | 1 | 1 | 0 | 14.108 | 27.119 | 210.657 | 252.546 | 41.447 | 1.328 | 295.593 |
| 8 / sqlite | 1 | 1 | 0 | 29.690 | 30.142 | 204.958 | 265.328 | 0.000 | 0.074 | 265.665 |
| 9 / mssql | 1 | 2 | 0 | 25.903 | 47.361 | 257.830 | 331.860 | 0.000 | 1.469 | 333.609 |
| 9 / sqlite | 1 | 2 | 0 | 29.256 | 43.542 | 213.061 | 286.610 | 0.000 | 0.048 | 287.557 |
| 10 / mssql | 1 | 2 | 0 | 21.460 | 44.465 | 227.815 | 294.469 | 0.000 | 1.338 | 298.133 |
| 10 / sqlite | 1 | 2 | 0 | 28.011 | 37.977 | 204.649 | 271.500 | 0.000 | 0.097 | 271.798 |
| 11 / mssql | 1 | 2 | 0 | 21.697 | 37.265 | 190.924 | 250.688 | 0.000 | 1.352 | 253.953 |
| 11 / sqlite | 1 | 2 | 0 | 19.707 | 23.740 | 212.020 | 256.250 | 0.000 | 0.203 | 257.317 |
| 12 / mssql | 1 | 2 | 0 | 14.665 | 31.561 | 202.049 | 249.110 | 0.000 | 1.350 | 252.573 |
| 12 / sqlite | 3 | 0 | 0 | 15.274 | 45.640 | 756.869 | 818.641 | 0.000 | 0.000 | 819.485 |
| 13 / mssql | 1 | 2 | 0 | 14.735 | 24.307 | 224.883 | 265.031 | 0.000 | 1.764 | 269.017 |
| 13 / sqlite | 2 | 2 | 0 | 15.093 | 35.335 | 444.601 | 496.220 | 0.000 | 0.105 | 496.593 |
| 14 / mssql | 1 | 2 | 0 | 15.287 | 38.242 | 378.123 | 432.813 | 0.000 | 1.380 | 436.359 |
| 14 / sqlite | 1 | 2 | 0 | 27.142 | 47.583 | 299.250 | 374.812 | 0.000 | 0.166 | 375.289 |
| 15 / mssql | 1 | 2 | 0 | 24.792 | 36.851 | 145.010 | 207.578 | 0.000 | 1.503 | 212.261 |
| 15 / sqlite | 3 | 0 | 0 | 0.018 | 24.709 | 516.214 | 541.830 | 0.000 | 0.000 | 542.037 |
| 16 / mssql | 1 | 1 | 0 | 43.126 | 30.901 | 229.462 | 304.188 | 0.000 | 1.960 | 307.133 |
| 16 / sqlite | 1 | 1 | 0 | 14.798 | 20.164 | 173.152 | 208.688 | 0.000 | 0.070 | 208.927 |
| 17 / mssql | 0 | 1 | 0 | 13.129 | 10.140 | 10.184 | 33.672 | 0.000 | 3.725 | 39.677 |
| 17 / sqlite | 2 | 1 | 0 | 27.990 | 31.728 | 217.936 | 278.469 | 0.000 | 0.042 | 278.669 |
| 18 / mssql | 1 | 2 | 0 | 29.260 | 30.753 | 131.647 | 192.531 | 0.000 | 3.771 | 196.483 |
| 18 / sqlite | 2 | 1 | 0 | 0.012 | 19.847 | 252.165 | 5153.922 | 0.000 | 0.000 | 5154.247 |
| 19 / mssql | 1 | 1 | 0 | 30.249 | 30.277 | 207.771 | 268.906 | 0.000 | 1.403 | 270.572 |
| 19 / sqlite | 1 | 1 | 0 | 27.685 | 31.020 | 179.137 | 238.375 | 0.000 | 0.039 | 238.663 |
| 20 / mssql | 1 | 1 | 0 | 31.994 | 51.194 | 469.269 | 553.031 | 0.000 | 1.403 | 554.835 |
| 20 / sqlite | 3 | 0 | 0 | 15.580 | 51.575 | 948.884 | 1017.016 | 0.000 | 0.000 | 1017.212 |
| 21 / mssql | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.000 | 0.050 |
| 21 / sqlite | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.000 | 8.389 |
| 22 / mssql | 1 | 2 | 0 | 20.779 | 57.113 | 196.799 | 275.422 | 0.000 | 3.687 | 281.191 |
| 22 / sqlite | 1 | 2 | 0 | 14.775 | 44.396 | 464.995 | 525.016 | 0.000 | 0.125 | 525.542 |
| 23 / mssql | 0 | 2 | 0 | 13.584 | 30.140 | 48.777 | 92.953 | 0.000 | 1.271 | 96.056 |
| 23 / sqlite | 3 | 0 | 0 | 14.626 | 30.351 | 1250.014 | 1295.921 | 0.000 | 0.000 | 1296.134 |
| 24 / mssql | 1 | 2 | 0 | 34.046 | 58.454 | 271.176 | 364.625 | 0.000 | 1.406 | 368.478 |
| 24 / sqlite | 2 | 2 | 0 | 14.729 | 57.557 | 672.057 | 745.532 | 0.000 | 0.117 | 746.092 |
| 25 / mssql | 0 | 2 | 0 | 15.631 | 35.766 | 232.740 | 284.625 | 0.000 | 1.488 | 288.848 |
| 25 / sqlite | 3 | 0 | 0 | 16.110 | 48.851 | 1095.922 | 1161.952 | 0.000 | 0.000 | 1162.134 |
| 26 / mssql | 1 | 0 | 0 | 0.005 | 11.503 | 286.906 | 298.968 | 0.000 | 3.769 | 305.181 |
| 26 / sqlite | 1 | 0 | 0 | 0.005 | 8.183 | 412.785 | 421.281 | 0.000 | 0.000 | 421.410 |
| 27 / mssql | 1 | 2 | 0 | 16.185 | 45.060 | 263.995 | 326.375 | 0.000 | 1.280 | 330.305 |
| 27 / sqlite | 1 | 2 | 0 | 17.771 | 52.686 | 276.663 | 348.001 | 0.000 | 0.151 | 348.489 |
| 28 / mssql | 1 | 2 | 0 | 21.360 | 45.722 | 335.133 | 403.062 | 0.000 | 1.290 | 407.034 |
| 28 / sqlite | 3 | 0 | 0 | 0.020 | 28.964 | 823.475 | 853.390 | 0.000 | 0.000 | 853.573 |
| 29 / mssql | 1 | 2 | 0 | 28.519 | 67.048 | 272.620 | 369.078 | 0.000 | 1.495 | 376.293 |
| 29 / sqlite | 1 | 2 | 0 | 15.461 | 37.279 | 422.366 | 475.985 | 0.000 | 0.091 | 476.253 |
| 30 / mssql | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.000 | 0.046 |
| 30 / sqlite | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.000 | 0.157 |
| 33 / CSV | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.026 | 0.063 |
| 33 / Excel (.xlsx) | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.033 | 0.093 |
| 34 / MSSQL | 0 | 1 | 0 | 0.005 | 6.898 | 12.637 | 19.782 | 0.000 | 0.236 | 20.154 |
| 34 / SQLite | 0 | 1 | 0 | 0.008 | 6.584 | 14.169 | 21.125 | 16.675 | 0.046 | 37.993 |
| 35 / CSV | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.024 | 0.068 |
| 35 / Excel (.xlsx) | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.031 | 0.091 |
| 36 / CSV | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.000 | 0.396 |
| 36 / Excel (.xlsx) | 0 | 0 | 0 | unavailable | unavailable | unavailable | 0.000 | 0.000 | 0.000 | 0.490 |
| 37 / MSSQL | 1 | 0 | 0 | 0.006 | 5.282 | 140.366 | 145.922 | 0.000 | 0.000 | 147.492 |
| 37 / SQLite | 1 | 0 | 0 | 0.005 | 3.976 | 135.235 | 139.532 | 120.519 | 0.000 | 260.162 |
| 38 / CSV | 1 | 0 | 0 | 0.006 | 2.222 | 116.947 | 119.422 | 0.000 | 0.050 | 120.126 |
| 38 / Excel (.xlsx) | 1 | 0 | 0 | 14.264 | 8.900 | 98.730 | 122.141 | 0.000 | 0.037 | 122.452 |
| 40 / mssql | 0 | 1 | 0 | 0.004 | 6.055 | 10.588 | 16.875 | 0.000 | 0.179 | 17.153 |
| 40 / mysql | 0 | 1 | 0 | 0.006 | 8.384 | 13.245 | 21.890 | 0.000 | 0.062 | 22.031 |
| 40 / sqlite | 0 | 1 | 0 | 0.006 | 8.352 | 11.486 | 20.109 | 0.000 | 0.033 | 20.254 |

## Captured-plan SQL checks (not live API passes)

These reuse previously captured real-model proposals, apply local repairs and execute deterministic SQL against the disposable fixture. Expected answers use independent reference queries. No new model inference is claimed; these checks do not increase the mandatory live count.

| Case | Repairs | Compilation + verification (s) | SQL execution + verification (s) | Correct |
|---|---:|---:|---:|---|
| 14 | 1 | 1.009 | 1.038 | True |
| 18 | 1 | 0.345 | 0.301 | True |
| 27 | 1 | 0.331 | 0.158 | True |

## Real React browser checks

Chromium 156.0.8078.4: 11.305s; passed: True; JavaScript errors: 0.

- Real login form and authenticated application
- Persisted Excel source enables chat directly after login without opening the file screen
- Real backend exposes only MSSQL and rejects MySQL connections and CSV uploads
- Existing Excel upload visible in source screen
- Only SQL Server offered; Windows authentication and automatic port available; upload picker accepts Excel only
- Real question submission, verified answer, 100 displayed rows and no mode selector
- All 26 pages reached; final five rows match sequence 2500 through 2504
- Previous page navigation restores the correct 100 rows
- Real browser full-result download includes all 2505 ordered rows and NULL values

Real React/Excel/API interaction; no fresh Qwen or OmniSQL inference claimed. These checks do not add new mandatory scenario IDs.

## Real React browser checks

Chromium 156.0.8078.4: 2.501s; passed: True; JavaScript errors: 0.

- Real login form and authenticated application
- Actual saved MSSQL answer renders exactly ten locations in independent rating order
- Displayed ratings match the independently calculated averages within display rounding
- Actual generated T-SQL and verified status are visible

Real browser display of the independently verified live MSSQL top-10 answer; no repeated inference. These checks do not add new mandatory scenario IDs.

## Real SQL Server supplemental checks

These are actual SQL Server executions using deterministic or previously captured verified IR. They do not claim fresh Qwen/OmniSQL/API inference or add mandatory live scenario IDs.

| Check | Correct | Seconds |
|---|---|---:|
| How many records are in RestaurantSales? | True | 0.143 |
| Calculate sum of net_amount from RestaurantSales | True | 0.033 |
| Give me the top 10 restaurant locations based on customer rating. | True | 0.193 |
| Find restaurants in Cedar with ratings above 4.5. | True | 0.206 |
| Find restaurants whose total sales exceed the overall average restaurant total sales. | True | 0.199 |
| Calculate total sales for each restaurant. | True | 0.181 |
| Show the highest-rated restaurant in each city. | True | 0.240 |
| Find the top 10 restaurants by revenue within each city. | True | 0.203 |
| 2505-row SQL Server streaming, pagination, full export and ownership | True | 0.111 |

Full traces and independent expected values are in `artifacts/live-restoration/`. The Excel-format 2505-row export checks are in `live-files.json`; historical SQL checks are in `live-large-sql.json`. Use the supported-source totals above for current acceptance; historical MySQL/CSV/SQLite results do not establish acceptance for the MSSQL/Excel policy. Earlier failures remain visible as historical evidence. Passing scenarios cover the stated fixtures and do not prove every natural-language interpretation or operation. Final regression results and remaining limits are in `ARCHITECTURE_RESTORATION.md`.
