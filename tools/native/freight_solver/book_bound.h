#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <new>
#include <tuple>
#include <vector>

namespace freight_solver {

class BookBound {
    using Int = std::int64_t;
    static constexpr std::size_t max_cells = 32 * 1024 * 1024 / sizeof(Int);
    static constexpr std::size_t max_moves = 256 * 1024;
    static constexpr std::size_t max_work = 48 * 1024 * 1024;

    struct Move {
        int from, to;
        std::size_t cost, books;
        Int profit;
    };

    // Each fatigue layer contains contiguous book capacities for each city.
    std::vector<Int> values_;
    std::size_t layer_size_ = 0;
    std::size_t book_count_ = 0;
    Int quantum_ = 0;

    template<class Checkpoint>
    static void discard_dominated(std::vector<Move>& moves, std::size_t book_count,
                                  Checkpoint& checkpoint) {
        std::sort(moves.begin(), moves.end(), [&](const Move& a, const Move& b) {
            checkpoint();
            const auto a_key = std::tie(a.from, a.to, a.cost, a.books);
            const auto b_key = std::tie(b.from, b.to, b.cost, b.books);
            return a_key == b_key ? a.profit > b.profit : a_key < b_key;
        });

        // Within a city pair, all earlier moves cost no more fatigue. A Fenwick
        // prefix maximum over book debits detects moves that also cost no more books.
        struct Prefix {
            std::size_t group = 0;
            Int profit = 0;
        };
        std::vector<Prefix> prefix(book_count + 1);
        std::size_t group = 0;
        std::size_t kept = 0;
        int from = -1;
        int to = -1;
        for (const auto& move : moves) {
            checkpoint();
            if (move.from != from || move.to != to) {
                from = move.from;
                to = move.to;
                ++group;
            }
            const std::size_t index = move.books + 1;
            bool dominated = false;
            for (std::size_t i = index; i != 0; i &= i - 1) {
                if (prefix[i].group == group && prefix[i].profit >= move.profit) {
                    dominated = true;
                    break;
                }
            }
            if (dominated) continue;
            for (std::size_t i = index; i <= book_count; i += i & -i) {
                if (prefix[i].group != group || prefix[i].profit < move.profit) {
                    prefix[i] = {group, move.profit};
                }
            }
            moves[kept++] = move;
        }
        moves.resize(kept);
    }

public:
    bool enabled() const { return quantum_ > 0; }

    Int upper(int city, Int fatigue, Int books) const {
        if (values_.empty()) return 0;
        const auto layer = static_cast<std::size_t>(fatigue / quantum_);
        return values_[layer * layer_size_ + static_cast<std::size_t>(city) * book_count_
                       + static_cast<std::size_t>(books)];
    }

    template<class Edges, class Cancel>
    static BookBound build(const Edges& edges, int cities, Int budget, Int minimum_cost,
                           Int initial_unit, Int book_cap, Cancel cancel) try {
        if (book_cap < 0 || cities <= 0 || minimum_cost <= 0 || budget < minimum_cost ||
            edges.size() > max_moves) return {};

        std::size_t since_poll = 0;
        auto checkpoint = [&](std::size_t work = 1) {
            since_poll += work;
            if (since_poll >= 8192) {
                since_poll = 0;
                cancel();
            }
        };
        Int max_books = 0;
        Int max_profit = 0;
        std::size_t usable_moves = 0;
        for (const auto& edge : edges) {
            checkpoint();
            if (edge.cost > budget) continue;
            if (edge.books < 0) return {};
            max_books = std::max(max_books, edge.books);
            if (edge.books <= book_cap) {
                max_profit = std::max(max_profit, edge.profit);
                ++usable_moves;
            }
        }
        if (max_books == 0 || book_cap / max_books >= budget / minimum_cost) return {};

        BookBound bound;
        if (max_profit == 0) {
            // Every affordable move earns at most zero, so stopping gives the ceiling.
            bound.quantum_ = 1;
            return bound;
        }
        if (book_cap >= static_cast<Int>(max_cells)) return {};
        const auto book_count = static_cast<std::size_t>(book_cap) + 1;
        const auto city_count = static_cast<std::size_t>(cities);
        if (city_count > max_cells / book_count) return {};
        const auto layer_size = city_count * book_count;
        const auto available_layers = max_cells / layer_size;
        if (available_layers < 2) return {};

        // Flooring both fatigue costs and remaining fatigue preserves every
        // feasible route. The cheapest move must still consume at least one bucket.
        const Int memory_unit = budget / static_cast<Int>(available_layers) + 1;
        Int quantum = std::max(memory_unit,
                              initial_unit > 0 ? std::min(initial_unit, minimum_cost) : minimum_cost);
        if (quantum > minimum_cost) return {};

        std::vector<Move> moves;
        moves.reserve(usable_moves);
        for (int attempt = 0; ; ++attempt) {
            cancel();
            const Int layers = budget / quantum;
            const Int max_legs = layers / (minimum_cost / quantum);
            if (max_profit > std::numeric_limits<Int>::max() / max_legs) return {};

            moves.clear();
            for (const auto& edge : edges) {
                checkpoint();
                if (edge.cost > budget || edge.books > book_cap) continue;
                moves.push_back({edge.from, edge.to, static_cast<std::size_t>(edge.cost / quantum),
                                 static_cast<std::size_t>(edge.books), edge.profit});
            }
            discard_dominated(moves, book_count, checkpoint);

            const auto last_layer = static_cast<std::size_t>(layers);
            std::size_t remaining_work = max_work;
            bool fits = true;
            for (const auto& move : moves) {
                checkpoint();
                const auto active_layers = last_layer - move.cost + 1;
                const auto row_work = book_count - move.books + 1;
                if (active_layers > remaining_work / row_work) {
                    fits = false;
                    break;
                }
                remaining_work -= active_layers * row_work;
            }
            if (!fits) {
                if (quantum == minimum_cost) return {};
                quantum = attempt == 0 && quantum <= minimum_cost / 2 ? quantum * 2 : minimum_cost;
                continue;
            }

            std::sort(moves.begin(), moves.end(), [&](const Move& a, const Move& b) {
                checkpoint();
                return std::tie(a.cost, a.from, a.to, a.books) <
                       std::tie(b.cost, b.from, b.to, b.books);
            });
            bound.values_.resize((last_layer + 1) * layer_size);
            auto* values = bound.values_.data();
            for (std::size_t layer = 1; layer <= last_layer; ++layer) {
                checkpoint();
                for (const auto& move : moves) {
                    if (move.cost > layer) break;
                    const auto book_states = book_count - move.books;
                    checkpoint(book_states + 1);
                    const auto* source = values + (layer - move.cost) * layer_size
                        + static_cast<std::size_t>(move.to) * book_count;
                    auto* target = values + layer * layer_size
                        + static_cast<std::size_t>(move.from) * book_count + move.books;
                    for (std::size_t b = 0; b < book_states; ++b) {
                        target[b] = std::max(target[b], move.profit + source[b]);
                    }
                }
            }
            bound.layer_size_ = layer_size;
            bound.book_count_ = book_count;
            bound.quantum_ = quantum;
            return bound;
        }
    } catch (const std::bad_alloc&) {
        // This table is optional. Allocation failure leaves the original bound available.
        return {};
    }
};

} // namespace freight_solver
