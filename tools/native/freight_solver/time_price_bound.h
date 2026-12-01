#pragma once

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <new>
#include <numeric>
#include <vector>

namespace freight_solver {

class TimePriceBound {
    using Int = std::int64_t;
    using Size = std::size_t;

    static constexpr Int missing = std::numeric_limits<Int>::min();
    static constexpr Int max_value = std::numeric_limits<Int>::max();
    static constexpr Int min_horizon_legs = 16;
    static constexpr int max_cities = 64;
    static constexpr int max_forms = 4096;
    static constexpr Size max_input_rows = 262'144;
    static constexpr Size max_spends = 512;
    static constexpr Size max_ride_cells = 1'048'576;
    static constexpr Size max_closure_work = 32'000'000;
    static constexpr Size no_form = std::numeric_limits<Size>::max();

    struct Move {
        Size pair;
        Int cost, profit;
    };
    struct Board {
        Int spent, next_spent, fare;
        int form, from, to;
    };

    Size cities_ = 0;
    Int budget_ = 0, cost_unit_ = 0, profit_unit_ = 1, scale_ = 0, price_ = 0;
    std::vector<Size> form_offsets_;
    std::vector<Int> spends_, empty_, rides_;

    static Int magnitude(Int value) { return value < 0 ? -value : value; }

    // Reserve the minimum signed value for missing paths.
    static bool add(Int a, Int b, Int& sum) {
        if ((b > 0 && a > max_value - b) || (b < 0 && a <= missing - b)) return false;
        sum = a + b;
        return sum != missing;
    }

    Size spend_index(Int spent) const {
        return static_cast<Size>(std::lower_bound(spends_.begin(), spends_.end(), spent) - spends_.begin());
    }

    template<class Offers, class Checkpoint>
    bool collect_boards(int forms, const Offers& offers, std::vector<Board>& boards,
                        Size& active_forms, Checkpoint& checkpoint) {
        boards.reserve(offers.size());
        for (const auto& offer : offers) {
            checkpoint();
            if (offer.form < 0 || offer.form >= forms || offer.from < 0 || offer.to < 0 ||
                static_cast<Size>(offer.from) >= cities_ || static_cast<Size>(offer.to) >= cities_ ||
                offer.spent < 0 || offer.used <= 0 || offer.used > max_value - offer.spent ||
                offer.fare == missing) return false;
            boards.push_back({offer.spent, offer.spent + offer.used, offer.fare,
                              offer.form, offer.from, offer.to});
        }
        std::sort(boards.begin(), boards.end(), [](const Board& a, const Board& b) {
            return a.spent < b.spent;
        });

        spends_.push_back(0);
        form_offsets_.assign(static_cast<Size>(forms), no_form);
        Size kept = 0;
        for (const auto& board : boards) {
            checkpoint();
            if (!std::binary_search(spends_.begin(), spends_.end(), board.spent)) continue;
            // Strictly increasing debits make one ascending pass sufficient.
            auto next = std::lower_bound(spends_.begin(), spends_.end(), board.next_spent);
            if (next == spends_.end() || *next != board.next_spent) {
                if (spends_.size() == max_spends) return false;
                spends_.insert(next, board.next_spent);
            }
            auto& offset = form_offsets_[board.form];
            if (offset == no_form) offset = active_forms++ * cities_ * cities_;
            boards[kept++] = board;
        }
        boards.resize(kept);
        return true;
    }

    template<class Checkpoint>
    void project(const std::vector<Move>& moves, Int price, std::vector<Int>& direct,
                 Checkpoint& checkpoint) const {
        std::fill(direct.begin(), direct.end(), missing);
        for (const auto& move : moves) {
            checkpoint();
            auto& weight = direct[move.pair];
            weight = std::max(weight, scale_ * move.profit - price * move.cost);
        }
    }

    template<class Checkpoint>
    bool positive_cycle(const std::vector<Int>& direct, Checkpoint& checkpoint) const {
        // All cities are reachable from an implicit zero-weight super-source.
        // Synchronous passes keep every distance within the bound for cities_ moves.
        std::array<Int, max_cities> current{};
        for (Size step = 0; step < cities_; ++step) {
            auto next = current;
            bool changed = false;
            for (Size from = 0; from < cities_; ++from) {
                checkpoint();
                const Int* weights = direct.data() + from * cities_;
                for (Size to = 0; to < cities_; ++to) {
                    if (weights[to] == missing) continue;
                    const Int candidate = current[from] + weights[to];
                    if (candidate <= next[to]) continue;
                    next[to] = candidate;
                    changed = true;
                }
            }
            if (!changed) return false;
            current = next;
        }
        return true;
    }

    template<class Checkpoint>
    bool choose_price(const std::vector<Move>& moves, Int largest_profit, std::vector<Int>& direct,
                      Checkpoint& checkpoint) {
        const Int ticks = budget_ / cost_unit_;
        const Int price_limit = max_value / 2 / ticks;
        scale_ = ticks;
        if (largest_profit > 0)
            scale_ = std::min(scale_, max_value / 2 / (static_cast<Int>(cities_) + 1) / largest_profit);
        for (const auto& move : moves) {
            checkpoint();
            if (move.profit > 0)
                scale_ = std::min(scale_, price_limit * move.cost / move.profit);
        }
        if (scale_ == 0) return false;

        // The maximum edge rate supplies a feasible bracket endpoint.
        Int high = 0;
        for (const auto& move : moves) {
            checkpoint();
            if (move.profit <= 0) continue;
            const Int profit = scale_ * move.profit;
            high = std::max(high, profit / move.cost + (profit % move.cost != 0));
        }
        // Each integer bisection scans the capped edge list once and uses at
        // most cities_ dense passes. Feasibility is monotone in the price.
        Int low = 0;
        while (low < high) {
            const Int middle = low + (high - low) / 2;
            project(moves, middle, direct, checkpoint);
            if (positive_cycle(direct, checkpoint)) low = middle + 1;
            else high = middle;
        }
        price_ = low;
        project(moves, price_, direct, checkpoint);
        return true;
    }

    template<class Checkpoint>
    bool close_paths(Int* paths, Checkpoint& checkpoint) const {
        for (Size city = 0; city < cities_; ++city) paths[city * cities_ + city] = 0;
        for (Size via = 0; via < cities_; ++via) {
            const Int* tail = paths + via * cities_;
            for (Size from = 0; from < cities_; ++from) {
                checkpoint();
                Int* row = paths + from * cities_;
                const Int prefix = row[via];
                if (prefix == missing) continue;
                for (Size to = 0; to < cities_; ++to) {
                    if (tail[to] == missing) continue;
                    Int total;
                    if (!add(prefix, tail[to], total)) return false;
                    row[to] = std::max(row[to], total);
                }
            }
        }
        return true;
    }

    template<class Checkpoint>
    bool close_rides(Checkpoint& checkpoint) {
        const Size cells = cities_ * cities_;
        std::vector<Int> direct(cells);
        for (Size offset = 0; offset < rides_.size(); offset += cells) {
            Int* paths = rides_.data() + offset;
            std::copy_n(paths, cells, direct.data());
            if (!close_paths(paths, checkpoint)) return false;
            // Restore a nonempty diagonal for boarding at the destination.
            // Off-diagonal paths already require a movement.
            for (Size city = 0; city < cities_; ++city) {
                checkpoint();
                Int best = missing;
                for (Size to = 0; to < cities_; ++to) {
                    const Int first = direct[city * cities_ + to];
                    const Int rest = paths[to * cities_ + city];
                    if (first == missing || rest == missing) continue;
                    Int total;
                    if (!add(first, rest, total)) return false;
                    best = std::max(best, total);
                }
                paths[city * cities_ + city] = best;
            }
        }
        return true;
    }

    template<class Stop, class Checkpoint>
    bool fold_spends(const std::vector<Int>& paths, const std::vector<Board>& boards,
                     Stop& can_stop, Checkpoint& checkpoint) {
        std::array<Int, max_cities> stops{};
        for (Size city = 0; city < cities_; ++city)
            stops[city] = can_stop(static_cast<int>(city)) ? 0 : missing;
        empty_.resize(spends_.size() * cities_, missing);
        Size next_board = boards.size();
        for (Size s = spends_.size(); s-- > 0;) {
            auto seeds = stops;
            while (next_board && boards[next_board - 1].spent == spends_[s]) {
                checkpoint();
                const auto& board = boards[--next_board];
                const Int ride = rides_[form_offsets_[board.form] + static_cast<Size>(board.from) * cities_ + board.to];
                const Int after = empty_[spend_index(board.next_spent) * cities_ + board.to];
                if (ride == missing || after == missing) continue;
                Int total;
                if (!add(ride, after, total) || !add(total, scale_ * (board.fare / profit_unit_), total)) return false;
                seeds[board.from] = std::max(seeds[board.from], total);
            }
            for (Size from = 0; from < cities_; ++from) {
                checkpoint();
                Int& best = empty_[s * cities_ + from];
                for (Size to = 0; to < cities_; ++to) {
                    const Int prefix = paths[from * cities_ + to];
                    if (prefix == missing || seeds[to] == missing) continue;
                    Int total;
                    if (!add(prefix, seeds[to], total)) return false;
                    best = std::max(best, total);
                }
            }
        }
        return true;
    }

public:
    bool enabled() const { return !empty_.empty(); }

    template<class Edges, class Offers, class Stop, class Checkpoint>
    static TimePriceBound build(int cities, int forms, Int budget, Int minimum_cost,
                                const Edges& edges, const Offers& offers, Stop can_stop,
                                Checkpoint checkpoint) try {
        if (cities < 1 || cities > max_cities || forms < 1 || forms > max_forms || minimum_cost <= 0 ||
            budget / minimum_cost < min_horizon_legs || edges.size() > max_input_rows ||
            offers.size() > max_input_rows) return {};

        TimePriceBound bound;
        bound.cities_ = static_cast<Size>(cities);
        bound.budget_ = budget;
        const Size cells = bound.cities_ * bound.cities_;
        Size active_forms = 0;
        std::vector<Board> boards;
        if (!bound.collect_boards(forms, offers, boards, active_forms, checkpoint) ||
            active_forms > max_ride_cells / cells ||
            active_forms + 1 > max_closure_work / cells / bound.cities_) return {};

        Int profit_unit = 0, largest_profit = 0;
        for (const auto& edge : edges) {
            checkpoint();
            if (edge.cost > budget) continue;
            if (edge.cost < minimum_cost || edge.form < 0 || edge.form >= forms ||
                edge.from < 0 || edge.from >= cities || edge.to < 0 || edge.to >= cities ||
                edge.profit == missing) return {};
            bound.cost_unit_ = std::gcd(bound.cost_unit_, edge.cost);
            const Int profit = magnitude(edge.profit);
            profit_unit = std::gcd(profit_unit, profit);
            largest_profit = std::max(largest_profit, profit);
        }
        if (bound.cost_unit_ == 0) return {};
        for (const auto& board : boards) {
            checkpoint();
            const Int fare = magnitude(board.fare);
            profit_unit = std::gcd(profit_unit, fare);
            largest_profit = std::max(largest_profit, fare);
        }
        bound.profit_unit_ = std::max<Int>(1, profit_unit);

        std::vector<Int> empty_paths(cells);
        {
            std::vector<Move> moves;
            moves.reserve(edges.size());
            for (const auto& edge : edges) {
                checkpoint();
                if (edge.cost > budget) continue;
                moves.push_back({static_cast<Size>(edge.from) * bound.cities_ + edge.to,
                                 edge.cost / bound.cost_unit_, edge.profit / bound.profit_unit_});
            }
            std::sort(moves.begin(), moves.end(), [](const Move& a, const Move& b) {
                if (a.pair != b.pair) return a.pair < b.pair;
                if (a.cost != b.cost) return a.cost < b.cost;
                return a.profit > b.profit;
            });
            Size kept = 0;
            for (const auto& move : moves) {
                checkpoint();
                if (kept && moves[kept - 1].pair == move.pair && moves[kept - 1].profit >= move.profit) continue;
                moves[kept++] = move;
            }
            moves.resize(kept);
            if (!bound.choose_price(moves, largest_profit / bound.profit_unit_, empty_paths, checkpoint)) return {};
        }
        if (!bound.close_paths(empty_paths.data(), checkpoint)) return {};

        bound.rides_.assign(active_forms * cells, missing);
        for (const auto& edge : edges) {
            checkpoint();
            if (edge.cost > budget) continue;
            const Size offset = bound.form_offsets_[edge.form];
            if (offset == no_form) continue;
            const Int profit = edge.profit / bound.profit_unit_;
            const Int cost = edge.cost / bound.cost_unit_;
            auto& weight = bound.rides_[offset + static_cast<Size>(edge.from) * bound.cities_ + edge.to];
            weight = std::max(weight, bound.scale_ * profit - bound.price_ * cost);
        }
        if (!bound.close_rides(checkpoint) || !bound.fold_spends(empty_paths, boards, can_stop, checkpoint)) return {};
        return bound;
    } catch (const std::bad_alloc&) {
        return {};
    }

    Int tighten(Int left, int city, Int spent, int loaded, int form, Int score, Int ceiling) const {
        if (!enabled() || left < 0 || left > budget_ || city < 0 || static_cast<Size>(city) >= cities_) return ceiling;
        const Size s = spend_index(spent);
        if (s == spends_.size() || spends_[s] != spent) return ceiling;
        const Int* row = empty_.data() + s * cities_;
        Int suffix = row[city];
        if (loaded >= 0) {
            if (static_cast<Size>(loaded) >= cities_ || form < 0 ||
                static_cast<Size>(form) >= form_offsets_.size()) return ceiling;
            const Size offset = form_offsets_[form];
            if (offset == no_form) return ceiling;
            const Int ride = rides_[offset + static_cast<Size>(city) * cities_ + loaded];
            if (ride == missing || row[loaded] == missing) return missing;
            if (!add(ride, row[loaded], suffix)) return ceiling;
        }
        if (suffix == missing) return missing;

        Int total;
        if (!add(suffix, price_ * (left / cost_unit_), total)) return ceiling;
        // Every true profit increment is an integer multiple of profit_unit_.
        Int remaining = total / scale_;
        if (total % scale_ < 0) --remaining;
        if (remaining > max_value / profit_unit_ || remaining < -max_value / profit_unit_) return ceiling;
        Int priced_ceiling;
        if (!add(score, remaining * profit_unit_, priced_ceiling)) return ceiling;
        return std::min(ceiling, priced_ceiling);
    }
};

} // namespace freight_solver
