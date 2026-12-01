#pragma once

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <new>
#include <numeric>
#include <tuple>
#include <utility>
#include <vector>

namespace freight_solver {

class LockedPassengerBound {
    using Int = std::int64_t;
    using Size = std::size_t;

    static constexpr Int max_value = std::numeric_limits<Int>::max();
    static constexpr Int impossible = std::numeric_limits<Int>::min();
    static constexpr int max_cities = 64;
    static constexpr unsigned no_lane = max_cities;
    static constexpr int max_forms = 4096;
    static constexpr Size max_spends = 256;
    static constexpr Size max_input_rows = 262'144;
    static constexpr Int max_buckets = 1024;
    static constexpr Size max_bytes = 96 * 1024 * 1024;
    static constexpr Size max_work = 250'000'000;
    static constexpr Int long_horizon = 35;

    struct Limits {
        Int buckets;
        Size bytes, work;
    };

    struct Quote {
        Int spent, next_spent, fare;
        int form, from, to;
        auto key() const { return std::tie(spent, form, from, to, next_spent); }
        auto signature() const { return std::tie(spent, from, to, next_spent, fare); }
    };
    struct RawMove {
        Int cost, profit;
        int from, to;
    };
    struct Move {
        Size cost, destination;
        Int profit;
    };
    struct Boarding {
        Size from, row_offset, slot, stride;
        Int fare;
    };
    struct Ride {
        Size group, offset, lanes = 0;
        std::array<unsigned char, max_cities> lane, departure;
    };
    struct SpendRow {
        Size offset = 0, width = 0;
        std::vector<Ride> rides;
        std::vector<Boarding> boards;
    };
    struct Layout {
        std::vector<Int> spends;
        std::vector<Size> form_groups, group_weights;
        std::vector<SpendRow> rows;
        Size width = 0, board_count = 0;
        Int largest_fare = 0;

        Size spend_index(Int spent) const {
            return static_cast<Size>(std::lower_bound(spends.begin(), spends.end(), spent) - spends.begin());
        }
        Size storage_bytes() const {
            Size bytes = spends.capacity() * sizeof(Int) +
                (form_groups.capacity() + group_weights.capacity()) * sizeof(Size) +
                rows.capacity() * sizeof(SpendRow);
            for (const auto& row : rows) {
                bytes += row.rides.capacity() * sizeof(Ride) + row.boards.capacity() * sizeof(Boarding);
            }
            return bytes;
        }
    };
    using RawGraph = std::vector<std::vector<RawMove>>;
    using Moves = std::vector<std::vector<Move>>;

    Layout layout_;
    Int unit_ = 0;
    Size cities_ = 0, buckets_ = 0;
    std::vector<std::int32_t> narrow_;
    std::vector<Int> wide_;

    static Int magnitude(Int value) { return value < 0 ? -value : value; }

    template<class Offers, class Checkpoint>
    static bool make_layout(Size cities, Size forms, const Offers& offers, Layout& layout,
                            Checkpoint& checkpoint) {
        std::vector<std::vector<Quote>> by_form(forms);
        layout.spends.push_back(0);
        {
            std::vector<Quote> quotes;
            quotes.reserve(offers.size());
            for (const auto& offer : offers) {
                checkpoint();
                if (offer.form < 0 || static_cast<Size>(offer.form) >= forms ||
                    offer.from < 0 || static_cast<Size>(offer.from) >= cities ||
                    offer.to < 0 || static_cast<Size>(offer.to) >= cities ||
                    offer.spent < 0 || offer.used <= 0 || offer.used > max_value - offer.spent ||
                    offer.fare == impossible) return false;
                quotes.push_back({offer.spent, offer.spent + offer.used, offer.fare,
                                  offer.form, offer.from, offer.to});
            }
            std::sort(quotes.begin(), quotes.end(), [](const Quote& a, const Quote& b) {
                return a.key() < b.key();
            });
            // Every debit increases spend. This pass keeps spends reachable
            // after relaxing the travel and formation restrictions on boarding.
            for (const auto& quote : quotes) {
                checkpoint();
                if (!std::binary_search(layout.spends.begin(), layout.spends.end(), quote.spent)) continue;
                auto next = std::lower_bound(layout.spends.begin(), layout.spends.end(), quote.next_spent);
                if (next == layout.spends.end() || *next != quote.next_spent) {
                    if (layout.spends.size() == max_spends) return false;
                    layout.spends.insert(next, quote.next_spent);
                }
                auto& signature = by_form[quote.form];
                if (!signature.empty() && signature.back().key() == quote.key()) {
                    signature.back().fare = std::max(signature.back().fare, quote.fare);
                } else {
                    signature.push_back(quote);
                }
            }
        }

        std::vector<Size> active;
        for (Size form = 0; form < forms; ++form) {
            if (!by_form[form].empty()) active.push_back(form);
        }
        std::sort(active.begin(), active.end(), [&](Size a, Size b) {
            const auto& left = by_form[a];
            const auto& right = by_form[b];
            if (left.size() != right.size()) return left.size() < right.size();
            return std::lexicographical_compare(left.begin(), left.end(), right.begin(), right.end(),
                [](const Quote& x, const Quote& y) { return x.signature() < y.signature(); });
        });
        layout.form_groups.resize(forms);
        std::vector<Size> representatives;
        for (Size form : active) {
            checkpoint();
            const auto& quotes = by_form[form];
            if (representatives.empty() ||
                !std::equal(quotes.begin(), quotes.end(), by_form[representatives.back()].begin(),
                            by_form[representatives.back()].end(), [](const Quote& x, const Quote& y) {
                                return x.signature() == y.signature();
                            })) {
                representatives.push_back(form);
            }
            layout.form_groups[form] = representatives.size();
        }

        layout.group_weights.resize(representatives.size() + 1);
        layout.group_weights[0] = layout.spends.size();
        layout.rows.resize(layout.spends.size());
        for (auto& row : layout.rows) row.width = cities;
        bool positive_fare = false;
        for (Size i = 0; i < representatives.size(); ++i) {
            const Size group = i + 1;
            const auto& quotes = by_form[representatives[i]];
            std::array<std::uint64_t, max_spends> destinations{}, same_city{};
            for (const auto& quote : quotes) {
                checkpoint();
                const Size next = layout.spend_index(quote.next_spent);
                const auto bit = std::uint64_t{1} << quote.to;
                destinations[next] |= bit;
                if (quote.from == quote.to) same_city[next] |= bit;
            }
            for (Size s = 0; s < layout.rows.size(); ++s) {
                checkpoint();
                if (!destinations[s]) continue;
                auto& row = layout.rows[s];
                Ride ride{};
                ride.group = group;
                ride.offset = row.width;
                ride.lane.fill(no_lane);
                ride.departure.fill(no_lane);
                Size departures = 0;
                for (Size city = 0; city < cities; ++city) {
                    const auto bit = std::uint64_t{1} << city;
                    if (destinations[s] & bit) ride.lane[city] = static_cast<unsigned char>(ride.lanes++);
                    if (same_city[s] & bit) ride.departure[city] = static_cast<unsigned char>(departures++);
                }
                row.width += cities * ride.lanes + departures;
                layout.group_weights[group] += ride.lanes;
                row.rides.push_back(ride);
            }
            for (const auto& quote : quotes) {
                checkpoint();
                const Size s = layout.spend_index(quote.spent);
                const Size next = layout.spend_index(quote.next_spent);
                const auto& ride = layout.rows[next].rides.back();
                const Size slot = quote.from == quote.to
                    ? cities * ride.lanes + ride.departure[quote.to]
                    : static_cast<Size>(quote.from) * ride.lanes + ride.lane[quote.to];
                // Keep the successor row index until the table offsets are assigned.
                layout.rows[s].boards.push_back({static_cast<Size>(quote.from), 0, ride.offset + slot,
                                                next, quote.fare});
                ++layout.board_count;
                positive_fare = positive_fare || quote.fare > 0;
                layout.largest_fare = std::max(layout.largest_fare, magnitude(quote.fare));
            }
        }
        if (!positive_fare) return false;
        for (auto& row : layout.rows) {
            row.offset = layout.width;
            layout.width += row.width;
        }
        for (auto& row : layout.rows) {
            for (auto& board : row.boards) {
                const auto& next = layout.rows[board.stride];
                board.row_offset = next.offset;
                board.stride = next.width;
            }
        }
        return true;
    }

    template<class Edges, class Checkpoint, class Include>
    static bool make_graph(Size cities, Int budget, Int minimum_cost, const Edges& edges,
                           const Layout& layout, RawGraph& raw, Int& exact_unit, Checkpoint& checkpoint,
                           const Include& include) {
        for (const auto& edge : edges) {
            checkpoint();
            if (edge.cost > budget || !include(edge)) continue;
            if (edge.cost < minimum_cost || edge.profit == impossible ||
                edge.form < 0 || static_cast<Size>(edge.form) >= layout.form_groups.size() ||
                edge.from < 0 || static_cast<Size>(edge.from) >= cities ||
                edge.to < 0 || static_cast<Size>(edge.to) >= cities) return false;
            const RawMove move{edge.cost, edge.profit, edge.from, edge.to};
            raw[0].push_back(move);
            const Size group = layout.form_groups[edge.form];
            if (group) raw[group].push_back(move);
        }
        for (auto& group : raw) {
            std::sort(group.begin(), group.end(), [](const RawMove& a, const RawMove& b) {
                const auto x = std::tie(a.from, a.to, a.cost);
                const auto y = std::tie(b.from, b.to, b.cost);
                return x < y || (x == y && a.profit > b.profit);
            });
            Size kept = 0;
            for (const auto& move : group) {
                checkpoint();
                if (kept && group[kept - 1].from == move.from && group[kept - 1].to == move.to &&
                    group[kept - 1].profit >= move.profit) continue;
                group[kept++] = move;
                exact_unit = std::gcd(exact_unit, move.cost);
            }
            group.resize(kept);
        }
        return exact_unit > 0;
    }

    template<class Checkpoint>
    static bool project(Size cities, Int unit, Size layers, const RawGraph& raw, const Layout& layout,
                        Moves& moves, Size& bytes, const Limits& limits, Size& minimum_bucket,
                        Int& largest_freight, Checkpoint& checkpoint) {
        const Size per_layer = limits.work / layers;
        if (layout.width > per_layer || layout.board_count > per_layer - layout.width) return false;
        Size work = (layout.width + layout.board_count) * layers;
        const Size move_rows = raw.size() * cities;
        if (move_rows > (limits.bytes - bytes) / sizeof(Moves::value_type)) return false;
        moves.resize(move_rows);
        if (moves.capacity() > (limits.bytes - bytes) / sizeof(Moves::value_type)) return false;
        bytes += moves.capacity() * sizeof(Moves::value_type);
        for (Size group = 0; group < raw.size(); ++group) {
            for (const auto& move : raw[group]) {
                checkpoint();
                const Size cost = static_cast<Size>(move.cost / unit);
                auto& outgoing = moves[group * cities + static_cast<Size>(move.from)];
                const Size to = static_cast<Size>(move.to);
                // The real-cost skyline has increasing profits within each pair.
                if (!outgoing.empty() && outgoing.back().destination == to && outgoing.back().cost == cost) {
                    outgoing.back().profit = move.profit;
                } else {
                    outgoing.push_back({cost, to, move.profit});
                }
            }
            for (Size from = 0; from < cities; ++from) {
                auto& outgoing = moves[group * cities + from];
                if (outgoing.capacity() > (limits.bytes - bytes) / sizeof(Move)) return false;
                bytes += outgoing.capacity() * sizeof(Move);
                if (bytes >= limits.bytes) return false;
                for (const auto& move : outgoing) {
                    checkpoint();
                    const Size iterations = layers - move.cost;
                    if (layout.group_weights[group] > (limits.work - work) / iterations) return false;
                    work += iterations * layout.group_weights[group];
                    minimum_bucket = std::min(minimum_bucket, move.cost);
                    largest_freight = std::max(largest_freight, magnitude(move.profit));
                }
                std::sort(outgoing.begin(), outgoing.end(), [](const Move& a, const Move& b) {
                    return a.cost < b.cost;
                });
            }
        }
        return minimum_bucket < layers;
    }

    template<class Value>
    static bool fits_values(Size legs, Int freight, Int fare) {
        // A path can have one extra fare if a boarding ends at the unreachable
        // sentinel. Reserve disjoint ranges for reachable and unreachable values.
        const Int allowance = std::numeric_limits<Value>::max() / 4 / static_cast<Int>(legs + 1);
        return freight <= allowance && fare <= allowance - freight;
    }

    template<class Value, class Checkpoint>
    static std::vector<Value> evaluate(Size cities, Size layers, const Layout& layout, const Moves& moves,
                                       Checkpoint& checkpoint) {
        constexpr Value bottom = std::numeric_limits<Value>::min() / 2;
        std::vector<Value> values(layers * layout.width);
        // Every boarding reads a row with strictly greater spend. Only moves
        // read the current spend, and they use strictly smaller fatigue layers.
        for (Size s = layout.rows.size(); s-- > 0;) {
            const auto& row = layout.rows[s];
            for (Size bucket = 0; bucket < layers; ++bucket) {
                Value* here = values.data() + layers * row.offset + bucket * row.width;
                for (Size from = 0; from < cities; ++from) {
                    checkpoint();
                    Value best = 0;
                    for (const auto& move : moves[from]) {
                        if (move.cost > bucket) break;
                        const auto* prior = here - move.cost * row.width;
                        best = std::max(best, static_cast<Value>(move.profit) + prior[move.destination]);
                    }
                    here[from] = best;
                }
                for (const auto& board : row.boards) {
                    checkpoint();
                    const Value loaded = values[layers * board.row_offset + bucket * board.stride + board.slot];
                    here[board.from] = std::max(here[board.from], static_cast<Value>(board.fare) + loaded);
                }
                for (const auto& ride : row.rides) {
                    Value* group = here + ride.offset;
                    const auto* outgoing = moves.data() + ride.group * cities;
                    for (Size from = 0; from < cities; ++from) {
                        checkpoint();
                        std::array<Value, max_cities> best;
                        std::fill_n(best.data(), ride.lanes, bottom);
                        for (const auto& move : outgoing[from]) {
                            if (move.cost > bucket) break;
                            const Value profit = static_cast<Value>(move.profit);
                            const auto* prior = group - move.cost * row.width + move.destination * ride.lanes;
                            for (Size lane = 0; lane < ride.lanes; ++lane) {
                                best[lane] = std::max(best[lane], profit + prior[lane]);
                            }
                        }
                        const unsigned lane = ride.lane[from];
                        if (lane != no_lane) {
                            const unsigned departure = ride.departure[from];
                            if (departure != no_lane) group[cities * ride.lanes + departure] = best[lane];
                            // A movement into this lane's destination reads the
                            // empty continuation. Same-city boarding uses the
                            // saved departure value and still requires a move.
                            best[lane] = here[from];
                        }
                        std::copy_n(best.data(), ride.lanes, group + from * ride.lanes);
                    }
                }
            }
        }
        return values;
    }

    template<class Value>
    static Int read_value(const std::vector<Value>& values, Size index) {
        const Value value = values[index];
        return value < -(std::numeric_limits<Value>::max() / 4) ? impossible : static_cast<Int>(value);
    }

    template<class Edges, class Offers, class Checkpoint, class Include>
    bool build_table(int cities, int forms, Int budget, Int minimum_cost, const Edges& edges,
                     const Offers& offers, Checkpoint& checkpoint, const Limits& limits,
                     bool fine, const Include& include, bool exact_only = false) try {
        if (cities < 1 || cities > max_cities || forms < 2 || forms > max_forms ||
            minimum_cost <= 0 || budget < minimum_cost || edges.size() > max_input_rows ||
            offers.empty() || offers.size() > max_input_rows) return false;
        const Size city_count = static_cast<Size>(cities);
        Layout layout;
        if (!make_layout(city_count, static_cast<Size>(forms), offers, layout, checkpoint)) return false;
        const Size layout_bytes = layout.storage_bytes();
        if (layout_bytes >= limits.bytes) return false;
        RawGraph raw(layout.group_weights.size());
        Int exact_unit = 0;
        if (!make_graph(city_count, budget, minimum_cost, edges, layout, raw, exact_unit,
                        checkpoint, include)) return false;

        // Prefer the exact cost divisor. Fine rounded tables use multiples of
        // that divisor and at least twice the legacy target resolution.
        const Int legacy_unit = std::min(minimum_cost, budget / 144 + (budget % 144 != 0));
        const Int quantum = fine ? exact_unit : 1;
        const Int exact_factor = exact_unit / quantum;
        const Int last_factor = exact_only ? exact_factor
            : std::max(exact_factor, legacy_unit / quantum / (fine ? 2 : 1));
        Int factor = std::max(exact_factor, (budget / quantum) / (limits.buckets + 1) + 1);
        while (factor <= last_factor) {
            const Int unit = factor * quantum;
            const Size layers = static_cast<Size>(budget / unit) + 1;
            Size bytes = layout_bytes;
            Size minimum_bucket = layers;
            Int largest_freight = 0;
            Moves moves;
            if (layout.width <= (limits.bytes - bytes) / sizeof(std::int32_t) / layers &&
                project(city_count, unit, layers, raw, layout, moves, bytes, limits,
                        minimum_bucket, largest_freight, checkpoint)) {
                // Count legs from the minimum cost in the deduplicated table.
                const Size legs = (layers - 1) / minimum_bucket;
                const bool narrow = fits_values<std::int32_t>(legs, largest_freight, layout.largest_fare);
                const Size value_bytes = narrow ? sizeof(std::int32_t) : sizeof(Int);
                if (layout.width <= (limits.bytes - bytes) / value_bytes / layers &&
                    (narrow || fits_values<Int>(legs, largest_freight, layout.largest_fare))) {
                    raw.clear();
                    if (narrow) narrow_ = evaluate<std::int32_t>(city_count, layers, layout, moves, checkpoint);
                    else wide_ = evaluate<Int>(city_count, layers, layout, moves, checkpoint);
                    for (auto& row : layout.rows) std::vector<Boarding>().swap(row.boards);
                    layout_ = std::move(layout);
                    cities_ = city_count;
                    buckets_ = layers - 1;
                    unit_ = unit;
                    return true;
                }
            }
            if (factor == last_factor) break;
            factor += std::min(last_factor - factor, std::max<Int>(1, factor / (fine ? 8 : 4)));
        }
        return false;
    } catch (const std::bad_alloc&) {
        return false;
    }

public:
    bool enabled() const { return unit_ != 0; }

    Size storage_bytes() const {
        return layout_.storage_bytes() + narrow_.capacity() * sizeof(std::int32_t) +
            wide_.capacity() * sizeof(Int);
    }

    template<class Edges, class Offers, class Checkpoint>
    bool build(int cities, int forms, Int budget, Int minimum_cost, const Edges& edges,
               const Offers& offers, Checkpoint& checkpoint, Size byte_limit = max_bytes) {
        const Limits limits{max_buckets, std::min(byte_limit, max_bytes), max_work};
        return build_table(cities, forms, budget, minimum_cost, edges, offers, checkpoint,
                           limits, false, [](const auto&) { return true; });
    }

    template<class Edges, class Offers, class Checkpoint>
    bool try_long_without_book_constraint(int cities, int forms, Int budget, Int minimum_cost,
                                          Int book_budget, const Edges& edges, const Offers& offers,
                                          Checkpoint& checkpoint) {
        constexpr int moderate_horizon_min_forms = 6;
        constexpr Int moderate_horizon = 20;
        const Int required_horizon = forms >= moderate_horizon_min_forms ? moderate_horizon : long_horizon;
        if (cities < 1 || cities > max_cities || forms < 2 || forms > max_forms ||
            minimum_cost <= 0 || budget / minimum_cost < required_horizon || edges.size() > max_input_rows ||
            offers.empty() || offers.size() > max_input_rows) return false;

        const bool unlimited_books = book_budget < 0;
        const auto include = [unlimited_books](const auto& edge) {
            return edge.books == 0 || (unlimited_books && edge.books > 0);
        };
        Int cheapest = budget;
        for (const auto& edge : edges) {
            checkpoint();
            if (edge.cost > budget) continue;
            // Unlimited books add no state to the table. With a finite
            // allowance and nonnegative debits, a debit above the root
            // allowance is unaffordable in every suffix.
            if (edge.books < 0 || (!unlimited_books && edge.books > 0 && edge.books <= book_budget))
                return false;
            if (include(edge)) cheapest = std::min(cheapest, edge.cost);
        }
        if (cheapest <= 0) return false;
        const Int horizon = budget / cheapest;
        if (horizon < required_horizon) return false;

        const bool exact_only = forms >= moderate_horizon_min_forms && horizon <= long_horizon;
        const Int growth = std::clamp<Int>(horizon - long_horizon, 0, 24);
        const Size extra = static_cast<Size>(growth);
        // The bucket cap excludes the zero-fatigue layer.
        const Limits limits = exact_only
            ? Limits{8192 - 1, 352 * 1024 * 1024, 1'490'000'000}
            : Limits{2048 + 256 * growth, (160 + 8 * extra) * 1024 * 1024,
                     650'000'000 + 35'000'000 * extra};
        return build_table(cities, forms, budget, cheapest, edges, offers, checkpoint, limits, true,
                           include, exact_only);
    }

    bool continuation(Int left, int city, Int spent, int loaded, int form, Int& remaining) const {
        if (!enabled() || left < 0 || city < 0 || static_cast<Size>(city) >= cities_) return false;
        const Size bucket = static_cast<Size>(left / unit_);
        const Size s = layout_.spend_index(spent);
        if (bucket > buckets_ || s == layout_.spends.size() || layout_.spends[s] != spent) return false;
        const auto& row = layout_.rows[s];
        Size slot = static_cast<Size>(city);
        if (loaded >= 0) {
            if (static_cast<Size>(loaded) >= cities_ || loaded == city || form < 0 ||
                static_cast<Size>(form) >= layout_.form_groups.size()) return false;
            const Size group = layout_.form_groups[form];
            const auto ride = std::lower_bound(row.rides.begin(), row.rides.end(), group,
                [](const Ride& candidate, Size id) { return candidate.group < id; });
            if (ride == row.rides.end() || ride->group != group || ride->lane[loaded] == no_lane) return false;
            slot = ride->offset + static_cast<Size>(city) * ride->lanes + ride->lane[loaded];
        }
        const Size index = (buckets_ + 1) * row.offset + bucket * row.width + slot;
        remaining = narrow_.empty() ? read_value(wide_, index) : read_value(narrow_, index);
        // An unreachable loaded slot has no finishing suffix. Zero is a valid
        // ceiling in that case and keeps the table sentinel out of arithmetic.
        if (remaining == impossible) remaining = 0;
        return true;
    }

    Int tighten(Int left, int city, Int spent, int loaded, int form, Int score, Int ceiling) const {
        Int remaining;
        if (!continuation(left, city, spent, loaded, form, remaining)) return ceiling;
        if ((remaining > 0 && score > max_value - remaining) ||
            (remaining < 0 && score < impossible - remaining)) return ceiling;
        return std::min(ceiling, score + remaining);
    }
};

class PassengerBound {
    using Int = std::int64_t;
    using Size = std::size_t;

    static constexpr Int impossible = std::numeric_limits<Int>::min();
    static constexpr Int max_value = std::numeric_limits<Int>::max();
    static constexpr Int target_buckets = 144;
    static constexpr Int max_buckets = 1024;
    static constexpr int max_cities = 64;
    static constexpr Size max_spends = 256;
    static constexpr Size max_edges = 1'000'000;
    static constexpr Size max_offers = 262'144;
    static constexpr Size max_cells = 48 * 1024 * 1024 / sizeof(Int);
    static constexpr Size max_work = 96'000'000;

    struct Travel {
        Size cost, destination;
        Int profit;
    };
    struct OfferRow {
        Int spent, next_spent, fare;
        int from, to;
        auto key() const { return std::tie(spent, from, to, next_spent); }
    };
    struct Boarding {
        Size empty, loaded;
        Int fare;
    };

    LockedPassengerBound locked_;
    Int unit_ = 0;
    Size layer_size_ = 0, spend_stride_ = 0, city_stride_ = 0;
    std::vector<Int> spends_, values_;
    std::vector<Size> load_slots_;

    static Int magnitude(Int value) { return value < 0 ? -value : value; }

public:
    template<class Edges, class Offers, class Checkpoint>
    void build(int cities, int forms, Int budget, Int minimum_cost, const Edges& edges,
               const Offers& offers, Int book_budget, Checkpoint checkpoint) {
        if (locked_.try_long_without_book_constraint(cities, forms, budget, minimum_cost,
                                                     book_budget, edges, offers, checkpoint)) return;
        build(cities, forms, budget, minimum_cost, edges, offers, std::move(checkpoint));
    }

    template<class Edges, class Offers, class Checkpoint>
    void build(int cities, int forms, Int budget, Int minimum_cost, const Edges& edges,
               const Offers& offers, Checkpoint checkpoint) try {
        if (locked_.build(cities, forms, budget, minimum_cost, edges, offers, checkpoint)) return;
        if (cities < 1 || cities > max_cities || minimum_cost <= 0 || budget < minimum_cost ||
            edges.size() > max_edges || offers.empty() || offers.size() > max_offers) return;

        const Int unit = std::min(minimum_cost, budget / target_buckets + (budget % target_buckets != 0));
        const Int budget_bucket = budget / unit;
        if (budget_bucket > max_buckets) return;
        const Size buckets = static_cast<Size>(budget_bucket);
        const Size layers = buckets + 1;
        const Size city_count = static_cast<Size>(cities);

        std::vector<Int> spends{0};
        std::vector<Size> load_slots(city_count, 0);
        Size city_stride = 1, spend_stride = 0, layer_size = 0, work = 0;
        Int largest_fare = 0;
        std::vector<Boarding> boards;
        {
            std::vector<OfferRow> rows;
            rows.reserve(offers.size());
            for (const auto& offer : offers) {
                checkpoint();
                if (offer.spent < 0 || offer.used <= 0 || offer.used > max_value - offer.spent ||
                    offer.from < 0 || offer.from >= cities || offer.to < 0 || offer.to >= cities ||
                    offer.fare == impossible) return;
                rows.push_back({offer.spent, offer.spent + offer.used, offer.fare, offer.from, offer.to});
            }
            std::sort(rows.begin(), rows.end(), [](const OfferRow& a, const OfferRow& b) {
                return a.key() < b.key();
            });

            // Every debit increases spend, so a single ascending pass finds all
            // reachable spend values after relaxing city and formation for reachability.
            Size distinct = 0;
            bool positive_fare = false;
            for (const auto& offer : rows) {
                checkpoint();
                if (!std::binary_search(spends.begin(), spends.end(), offer.spent)) continue;
                auto next = std::lower_bound(spends.begin(), spends.end(), offer.next_spent);
                if (next == spends.end() || *next != offer.next_spent) {
                    if (spends.size() == max_spends) return;
                    spends.insert(next, offer.next_spent);
                }
                auto& slot = load_slots[offer.to];
                if (slot == 0) slot = city_stride++;
                positive_fare = positive_fare || offer.fare > 0;
                if (distinct && rows[distinct - 1].key() == offer.key()) {
                    auto& fare = rows[distinct - 1].fare;
                    fare = std::max(fare, offer.fare);
                } else {
                    rows[distinct++] = offer;
                }
            }
            if (!positive_fare) return;

            spend_stride = city_count * city_stride;
            layer_size = spends.size() * spend_stride;
            if (layers > max_cells / layer_size) return;
            work = buckets * spends.size() * city_count;
            if (work > max_work || distinct > (max_work - work) / buckets) return;
            work += distinct * buckets;
            boards.reserve(distinct);
            for (Size i = 0; i < distinct; ++i) {
                checkpoint();
                const auto& offer = rows[i];
                const Size spent = static_cast<Size>(std::lower_bound(spends.begin(), spends.end(), offer.spent) - spends.begin());
                const Size next = static_cast<Size>(std::lower_bound(spends.begin(), spends.end(), offer.next_spent) - spends.begin());
                const Size empty = spent * spend_stride + static_cast<Size>(offer.from) * city_stride;
                const Size loaded = next * spend_stride + static_cast<Size>(offer.from) * city_stride + load_slots[offer.to];
                boards.push_back({empty, loaded, offer.fare});
                largest_fare = std::max(largest_fare, magnitude(offer.fare));
            }
        }

        std::vector<std::vector<Travel>> moves(city_count);
        Int largest_freight = 0;
        {
            std::vector<Int> best(city_count * city_count * layers, impossible);
            for (const auto& edge : edges) {
                checkpoint();
                if (edge.cost > budget) continue;
                if (edge.cost < minimum_cost || edge.from < 0 || edge.from >= cities ||
                    edge.to < 0 || edge.to >= cities || edge.profit == impossible) return;
                const Size cost = static_cast<Size>(edge.cost / unit);
                const Size pair = static_cast<Size>(edge.from) * city_count + static_cast<Size>(edge.to);
                auto& profit = best[pair * layers + cost];
                profit = std::max(profit, edge.profit);
            }
            for (Size from = 0; from < city_count; ++from) {
                auto& outgoing = moves[from];
                for (Size to = 0; to < city_count; ++to) {
                    const Int* profits = best.data() + (from * city_count + to) * layers;
                    Int cheaper = impossible;
                    for (Size cost = 1; cost < layers; ++cost) {
                        checkpoint();
                        const Int profit = profits[cost];
                        if (profit <= cheaper) continue;
                        // A cheaper move to the same city with at least this
                        // profit preserves every available continuation.
                        cheaper = profit;
                        const Size move_work = (layers - cost) * spends.size() * city_stride;
                        if (move_work > max_work - work) return;
                        work += move_work;
                        outgoing.push_back({cost, to, profit});
                        largest_freight = std::max(largest_freight, magnitude(profit));
                    }
                }
                std::sort(outgoing.begin(), outgoing.end(), [](const Travel& a, const Travel& b) {
                    return a.cost < b.cost;
                });
            }
        }

        // Every recorded fare is paired with a movement. The rounded leg limit
        // bounds both the freight and fare term counts, even if they are negative.
        const Int legs = budget_bucket / (minimum_cost / unit);
        const Int per_leg = max_value / legs;
        if (largest_freight > per_leg || largest_fare > per_leg - largest_freight) return;

        std::vector<Int> values(layers * layer_size, impossible);
        for (Size i = 0; i < layer_size; i += city_stride) {
            checkpoint();
            values[i] = 0;
        }
        for (Size bucket = 1; bucket < layers; ++bucket) {
            Int* layer = values.data() + bucket * layer_size;
            for (Size spent = 0; spent < spends.size(); ++spent) {
                Int* current = layer + spent * spend_stride;
                for (Size from = 0; from < city_count; ++from) {
                    checkpoint();
                    Int* here = current + from * city_stride;
                    here[0] = 0;
                    for (const auto& move : moves[from]) {
                        if (move.cost > bucket) break;
                        checkpoint();
                        const Int* previous = current - move.cost * layer_size + move.destination * city_stride;
                        const Size delivered = load_slots[move.destination];
                        for (Size load = 1; load < city_stride; ++load) {
                            const Int rest = previous[load == delivered ? 0 : load];
                            if (rest != impossible) here[load] = std::max(here[load], move.profit + rest);
                        }
                        here[0] = std::max(here[0], move.profit + previous[0]);
                    }
                }
            }
            // Boarding starts a load in this layer. The loaded value includes
            // at least one movement and unlocks boarding only upon delivery.
            for (const auto& board : boards) {
                checkpoint();
                const Int loaded = layer[board.loaded];
                if (loaded != impossible) layer[board.empty] = std::max(layer[board.empty], board.fare + loaded);
            }
        }

        spends_.swap(spends);
        load_slots_.swap(load_slots);
        values_.swap(values);
        unit_ = unit;
        layer_size_ = layer_size;
        spend_stride_ = spend_stride;
        city_stride_ = city_stride;
    } catch (const std::bad_alloc&) {
        // Construction is optional and only publishes a completed table.
    }

    Int tighten(Int left, int city, Int spent, int loaded, int form, Int score, Int ceiling) const {
        if (locked_.enabled()) return locked_.tighten(left, city, spent, loaded, form, score, ceiling);
        if (values_.empty()) return ceiling;
        const auto pos = std::lower_bound(spends_.begin(), spends_.end(), spent);
        if (pos == spends_.end() || *pos != spent) return ceiling;
        const Size slot = loaded < 0 ? 0 : load_slots_[loaded];
        if (loaded >= 0 && slot == 0) return ceiling;

        // The sum of floored movement costs is at most the floor of their sum.
        // Flooring the remaining budget therefore admits every exact suffix.
        const Size index = static_cast<Size>(left / unit_) * layer_size_ +
            static_cast<Size>(pos - spends_.begin()) * spend_stride_ +
            static_cast<Size>(city) * city_stride_ + slot;
        const Int remaining = values_[index];
        if (remaining == impossible) return std::min(ceiling, score);
        if ((remaining > 0 && score > max_value - remaining) ||
            (remaining < 0 && score < impossible - remaining)) return ceiling;
        return std::min(ceiling, score + remaining);
    }
};

} // namespace freight_solver
